from __future__ import annotations

import hashlib
import hmac
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiohttp import ClientSession
from aiohttp.test_utils import TestServer

from bot import repo
from bot.db import Database
from bot.providers import CryptoBotProvider, LolzProvider
from bot.services.container import Services
from bot.services.payments import PaymentService
from bot.web import create_app


class FakeAccess:
    async def is_in_chat(self, user_id: int) -> bool:
        return True

    async def send_invite(self, user_id: int, **_: object) -> bool:
        return True

    async def kick(self, user_id: int, **_: object) -> bool:
        return True

    async def check_bot_rights(self) -> None:
        return None

    async def reconcile(self) -> None:
        return None


def make_config() -> SimpleNamespace:
    return SimpleNamespace(
        public_base_url="https://example.com",
        tribute_enabled=False,
        cryptopay_enabled=True,
        lolz_enabled=True,
        tribute_api_key="",
        tg_webhook_url="https://example.com/tg/webhook",
        tg_webhook_secret="secret",
        enabled_providers=("cryptobot", "lolz"),
        reconcile_minutes=10,
        admin_ids=frozenset(),
        grace_seconds=0,
    )


async def make_order(db: Database, provider: str, external_id: str, amount: str, currency: str) -> int:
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
    await repo.set_order_external(
        db,
        order_id=order_id,
        provider=provider,
        external_id=external_id,
        payment_url="https://pay.example/1",
        charge_amount=amount,
        charge_currency=currency,
    )
    return order_id


@pytest.fixture
async def web_env(tmp_path):
    config = make_config()
    db = Database(tmp_path / "web.db")
    bot = Bot(token="1:x", default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    bot.set_webhook = AsyncMock()
    bot.set_my_commands = AsyncMock()
    bot.send_message = AsyncMock()

    cryptobot = CryptoBotProvider("123:ABC")
    lolz = LolzProvider("token", "1", "lolz-secret")
    access = FakeAccess()
    payments = PaymentService(
        config=config,
        db=db,
        bot=bot,
        access=access,
        cryptobot=cryptobot,
        lolz=lolz,
    )
    services = Services(
        config=config,
        db=db,
        bot=bot,
        tribute=None,
        cryptobot=cryptobot,
        lolz=lolz,
        access=access,
        payments=payments,
    )
    dp = Dispatcher(storage=MemoryStorage())
    dp["services"] = services
    app = create_app(services, dp)
    server = TestServer(app)
    await server.start_server()
    try:
        yield server, db
    finally:
        await server.close()
        await bot.session.close()


async def post(server: TestServer, path: str, data: bytes, headers: dict[str, str]) -> int:
    async with (
        ClientSession(base_url=str(server.make_url("/"))) as session,
        session.post(path, data=data, headers=headers) as response,
    ):
        return response.status


async def test_cryptobot_webhook_grants_access(web_env) -> None:
    server, db = web_env
    order_id = await make_order(db, "cryptobot", "42", "3.32", "USDT")

    body = json.dumps(
        {
            "update_type": "invoice_paid",
            "payload": {
                "invoice_id": 42,
                "payload": str(order_id),
                "amount": "3.32",
                "asset": "USDT",
                "status": "paid",
            },
        }
    ).encode()
    signature = hmac.new(
        hashlib.sha256(b"123:ABC").digest(), body, hashlib.sha256
    ).hexdigest()

    status = await post(
        server,
        "/cryptobot/webhook",
        body,
        {"crypto-pay-api-signature": signature},
    )
    assert status == 200
    assert await repo.access_until(db, 42) > 0


async def test_cryptobot_webhook_rejects_bad_signature(web_env) -> None:
    server, db = web_env
    await make_order(db, "cryptobot", "42", "3.32", "USDT")
    body = json.dumps(
        {
            "payload": {
                "invoice_id": 42,
                "payload": "1",
                "amount": "3.32",
                "asset": "USDT",
                "status": "paid",
            }
        }
    ).encode()

    status = await post(
        server,
        "/cryptobot/webhook",
        body,
        {"crypto-pay-api-signature": "bad"},
    )
    assert status == 403
    assert await repo.access_until(db, 42) == 0


async def test_lolz_webhook_grants_access(web_env) -> None:
    server, db = web_env
    order_id = await make_order(db, "lolz", "777", "299.00", "RUB")

    body = json.dumps(
        {
            "invoice_id": 777,
            "payment_id": str(order_id),
            "amount": 299.0,
            "currency": "RUB",
            "status": "paid",
            "is_test": False,
        }
    ).encode()

    status = await post(
        server, "/lolz/webhook", body, {"x-secret-key": "lolz-secret"}
    )
    assert status == 200
    assert await repo.access_until(db, 42) > 0
