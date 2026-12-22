"""aiohttp application: Telegram + payment webhooks, health, reconciler."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging

from aiogram import Dispatcher
from aiogram.types import BotCommand, BotCommandScopeDefault
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from aiohttp import web

from . import repo
from .domain import verify_tribute_signature
from .services.container import Services
from .services.payments import WebhookRejected

log = logging.getLogger(__name__)

MAX_WEBHOOK_BYTES = 262_144
RECONCILE_TASK_KEY: web.AppKey[asyncio.Task[None]] = web.AppKey(
    "reconcile_task", asyncio.Task
)
CRYPTO_TASK_KEY: web.AppKey[asyncio.Task[None]] = web.AppKey(
    "crypto_task", asyncio.Task
)

TG_ALLOWED_UPDATES = [
    "message",
    "callback_query",
    "chat_member",
    "chat_join_request",
    "my_chat_member",
    "channel_post",
    "edited_message",
    "edited_channel_post",
    "pre_checkout_query",
]


async def _reconcile_loop(services: Services) -> None:
    await asyncio.sleep(5)
    log.info(
        "reconcile loop started: orders every %s min",
        services.config.reconcile_minutes,
    )
    while True:
        try:
            applied = await repo.apply_scheduled_plan_prices(services.db)
            if applied:
                log.info("scheduled plan prices applied: %s", applied)
            await services.access.reconcile()
            await services.payments.reconcile_pending_orders()
            if services.teaser is not None:
                await services.teaser.maybe_daily_digest()
            if services.revenue is not None:
                await services.revenue.maybe_daily_post()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the loop must survive one bad pass
            log.exception("reconcile failed")
        await asyncio.sleep(services.config.reconcile_minutes * 60)


async def _crypto_loop(services: Services) -> None:
    await asyncio.sleep(15)
    log.info("crypto reconcile loop started: every 60 s")
    while True:
        try:
            if services.crypto is not None:
                await services.crypto.reconcile()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the loop must survive one bad pass
            log.exception("crypto reconcile failed")
        await asyncio.sleep(60)


def create_app(services: Services, dispatcher: Dispatcher) -> web.Application:
    config = services.config
    app = web.Application()

    async def health(_: web.Request) -> web.Response:
        return web.json_response({"ok": True, "service": "tribute-access-bot"})

    async def tribute_webhook(request: web.Request) -> web.Response:
        body = await request.read()
        signature = request.headers.get("trbt-signature")
        if not verify_tribute_signature(config.tribute_api_key, body, signature):
            log.warning("tribute webhook: invalid signature from %s", request.remote)
            return web.json_response({"ok": False, "error": "invalid signature"}, status=401)

        try:
            envelope = json.loads(body)
        except ValueError:
            return web.json_response({"ok": False, "error": "invalid json"}, status=400)
        if not isinstance(envelope, dict):
            return web.json_response({"ok": False, "error": "invalid payload"}, status=400)

        try:
            await services.payments.handle_tribute_event(envelope)
        except Exception:  # noqa: BLE001 - return 500 so Tribute retries
            log.exception("tribute webhook processing failed")
            return web.json_response({"ok": False, "error": "processing failed"}, status=500)

        return web.json_response({"ok": True})

    async def _provider_webhook(
        request: web.Request, provider_name: str, handler, header: str
    ) -> web.Response:
        body = await request.read()
        if len(body) > MAX_WEBHOOK_BYTES:
            return web.json_response({"ok": False, "error": "payload too large"}, status=413)

        provider = getattr(services.payments, provider_name, None)
        if provider is None:
            return web.json_response({"ok": False, "error": "provider disabled"}, status=404)

        signature = request.headers.get(header)
        if not provider.verify_webhook(body, signature):
            log.warning("%s webhook: invalid signature from %s", provider_name, request.remote)
            return web.json_response({"ok": False, "error": "invalid signature"}, status=403)

        try:
            payload = json.loads(body)
        except ValueError:
            return web.json_response({"ok": False, "error": "invalid json"}, status=400)

        try:
            await handler(payload)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except WebhookRejected as exc:
            log.warning("%s webhook rejected: %s", provider_name, exc)
            return web.json_response({"ok": False, "error": "rejected"}, status=403)
        except Exception:  # noqa: BLE001 - return 500 so the provider retries
            log.exception("%s webhook processing failed", provider_name)
            return web.json_response({"ok": False, "error": "processing failed"}, status=500)

        return web.json_response({"ok": True})

    async def _xrocket_provider_webhook(
        request: web.Request, services_obj: Services, signature: str
    ) -> web.Response:
        body = await request.read()
        if len(body) > MAX_WEBHOOK_BYTES:
            return web.json_response({"ok": False, "error": "payload too large"}, status=413)
        provider = getattr(services_obj.payments, "xrocket", None)
        if provider is None:
            return web.json_response({"ok": False, "error": "provider disabled"}, status=404)
        if not provider.verify_webhook(body, signature):
            log.warning("xrocket webhook: invalid signature from %s", request.remote)
            return web.json_response({"ok": False, "error": "invalid signature"}, status=403)
        try:
            payload = json.loads(body)
        except ValueError:
            return web.json_response({"ok": False, "error": "invalid json"}, status=400)
        try:
            await services_obj.payments.handle_xrocket_event(payload)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except WebhookRejected as exc:
            log.warning("xrocket webhook rejected: %s", exc)
            return web.json_response({"ok": False, "error": "rejected"}, status=403)
        except Exception:  # noqa: BLE001 - return 500 so xRocket retries
            log.exception("xrocket webhook processing failed")
            return web.json_response({"ok": False, "error": "processing failed"}, status=500)
        return web.json_response({"ok": True})

    async def cryptobot_webhook(request: web.Request) -> web.Response:
        return await _provider_webhook(
            request,
            "cryptobot",
            services.payments.handle_cryptobot_event,
            "crypto-pay-api-signature",
        )

    async def lolz_webhook(request: web.Request) -> web.Response:
        return await _provider_webhook(
            request,
            "lolz",
            services.payments.handle_lolz_event,
            "x-secret-key",
        )

    async def xrocket_webhook(request: web.Request) -> web.Response:
        # xRocket Pay signature is spread across three headers:
        # Signature-Version, Signature-Timestamp and Signature.
        signature = "\n".join(
            (
                request.headers.get("Signature-Version", ""),
                request.headers.get("Signature-Timestamp", ""),
                request.headers.get("Signature", ""),
            )
        )
        return await _xrocket_provider_webhook(request, services, signature)

    async def payment_success(_: web.Request) -> web.Response:
        return web.Response(
            text=(
                "<!doctype html><meta charset='utf-8'>"
                "<title>Оплата получена / Payment received</title>"
                "<h1>Оплата получена / Payment received</h1>"
                "<p>Вернись в Telegram — бот пришлёт ссылку в канал.<br>"
                "Return to Telegram — the bot will send the channel link.</p>"
            ),
            content_type="text/html",
        )

    async def payment_fail(_: web.Request) -> web.Response:
        return web.Response(
            text=(
                "<!doctype html><meta charset='utf-8'>"
                "<title>Оплата не завершена / Payment not completed</title>"
                "<h1>Оплата не завершена / Payment not completed</h1>"
                "<p>Вернись в Telegram и попробуй ещё раз.<br>"
                "Return to Telegram and try again.</p>"
            ),
            content_type="text/html",
        )

    app.router.add_get("/health", health)
    app.router.add_get("/payment/success", payment_success)
    app.router.add_get("/payment/fail", payment_fail)
    if config.tribute_enabled:
        app.router.add_post("/tribute/webhook", tribute_webhook)
    if config.cryptopay_enabled:
        app.router.add_post("/cryptobot/webhook", cryptobot_webhook)
    if config.lolz_enabled:
        app.router.add_post("/lolz/webhook", lolz_webhook)
    if getattr(config, "xrocket_enabled", False):
        app.router.add_post("/xrocket/webhook", xrocket_webhook)

    tg_handler = SimpleRequestHandler(
        dispatcher=dispatcher,
        bot=services.bot,
        secret_token=config.tg_webhook_secret,
    )
    tg_handler.register(app, path="/tg/webhook")

    async def on_startup(_: web.Application) -> None:
        await services.db.connect()
        bot_username = getattr(config, "bot_username", "")
        if bot_username:
            await repo.set_setting(services.db, "bot_username", bot_username)

        if (
            getattr(config, "key_offer_enabled", False)
            and await repo.get_setting(services.db, "key_offer_seeded") is None
        ):
            if await repo.count_key_offers(services.db, active_only=False) == 0:
                await repo.add_key_offer(
                    services.db,
                    title=getattr(config, "key_offer_title", "Azure GPT API"),
                    description=getattr(config, "key_offer_desc", ""),
                    price=getattr(config, "key_offer_price", "20"),
                    currency=getattr(config, "key_offer_currency", "USD"),
                    payments=getattr(config, "key_offer_payments", ""),
                )
            await repo.set_setting(services.db, "key_offer_seeded", "1")

        await services.bot.set_webhook(
            url=config.tg_webhook_url,
            secret_token=config.tg_webhook_secret,
            allowed_updates=TG_ALLOWED_UPDATES,
            drop_pending_updates=False,
        )
        commands = [
            ("start", "Меню и покупка", "Menu & buy"),
            ("my", "Моя подписка", "My subscription"),
            ("ref", "Реферальная ссылка", "Referral link"),
            ("promo", "Промокод", "Promo code"),
            ("docs", "Документы и поддержка", "Docs & support"),
            ("lang", "Язык", "Language"),
            ("cancel", "Отключить автопродление", "Disable auto-renewal"),
            ("resume", "Возобновить подписку", "Resume subscription"),
            ("id", "Мой Telegram ID", "My Telegram ID"),
        ]
        await services.bot.set_my_commands(
            [BotCommand(command=cmd, description=ru) for cmd, ru, _ in commands]
        )
        # Telegram shows the localized menu to clients with the English UI language.
        await services.bot.set_my_commands(
            [BotCommand(command=cmd, description=en) for cmd, _, en in commands],
            scope=BotCommandScopeDefault(language_code="en"),
        )
        await services.access.check_bot_rights()
        app[RECONCILE_TASK_KEY] = asyncio.create_task(
            _reconcile_loop(services), name="reconcile"
        )
        if services.crypto is not None:
            app[CRYPTO_TASK_KEY] = asyncio.create_task(
                _crypto_loop(services), name="crypto"
            )
        log.info(
            "started: telegram=%s providers=%s",
            config.tg_webhook_url,
            ", ".join(config.enabled_providers),
        )

    async def on_shutdown(_: web.Application) -> None:
        task: asyncio.Task[None] | None = app.get(RECONCILE_TASK_KEY)
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        crypto_task: asyncio.Task[None] | None = app.get(CRYPTO_TASK_KEY)
        if crypto_task is not None:
            crypto_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await crypto_task
        if services.tribute is not None:
            await services.tribute.close()
        await services.db.close()

    app.on_startup.append(on_startup)
    app.on_shutdown.append(on_shutdown)
    setup_application(app, dispatcher, bot=services.bot)
    return app
