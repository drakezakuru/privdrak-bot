from __future__ import annotations

import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiohttp import web

from .config import Config
from .db import Database
from .providers import BitgetClient, CryptoBotProvider, LolzProvider, XRocketProvider
from .services.access import AccessService
from .services.container import Services
from .services.crypto import CryptoDepositService
from .services.llm import HermesClient
from .services.payments import PaymentService
from .services.revenue import RevenueService
from .services.teaser import TeaserService
from .telegram import admin, handlers, membership, reviews, teaser_approval
from .tribute import TributeClient
from .web import create_app


def main() -> None:
    config = Config.load()
    logging.basicConfig(
        level=getattr(logging, config.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    bot = Bot(
        token=config.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    db = Database(config.db_path)
    tribute = (
        TributeClient(
            api_key=config.tribute_api_key,
            base_url=config.tribute_base_url,
            shop_id=config.tribute_shop_id,
        )
        if config.tribute_enabled
        else None
    )
    cryptobot = (
        CryptoBotProvider(
            config.cryptopay_token,
            asset=config.cryptopay_asset,
            api_url=config.cryptopay_api_url,
        )
        if config.cryptopay_enabled
        else None
    )
    lolz = (
        LolzProvider(
            config.lolz_token,
            config.lolz_merchant_id,
            config.lolz_merchant_secret,
            api_url=config.lolz_api_url,
        )
        if config.lolz_enabled
        else None
    )
    xrocket = (
        XRocketProvider(
            config.xrocket_token,
            config.xrocket_webhook_secret,
            api_url=config.xrocket_api_url,
        )
        if config.xrocket_enabled
        else None
    )
    access = AccessService(config=config, db=db, bot=bot)
    bitget = (
        BitgetClient(
            api_key=config.bitget_api_key,
            api_secret=config.bitget_api_secret,
            passphrase=config.bitget_passphrase,
        )
        if config.bitget_enabled
        else None
    )
    payments = PaymentService(
        config=config,
        db=db,
        bot=bot,
        access=access,
        tribute=tribute,
        cryptobot=cryptobot,
        lolz=lolz,
        xrocket=xrocket,
    )
    crypto = (
        CryptoDepositService(
            config=config,
            db=db,
            bot=bot,
            access=access,
            bitget=bitget,
            payments=payments,
        )
        if bitget is not None
        else None
    )
    teaser = TeaserService(
        config=config,
        db=db,
        bot=bot,
        llm=(
            HermesClient(
                url=config.hermes_url,
                models=config.hermes_models,
                api_key=config.hermes_api_key,
                timeout=config.hermes_timeout,
            )
            if config.hermes_url
            else None
        ),
    )
    services = Services(
        config=config,
        db=db,
        bot=bot,
        tribute=tribute,
        cryptobot=cryptobot,
        lolz=lolz,
        xrocket=xrocket,
        bitget=bitget,
        crypto=crypto,
        access=access,
        payments=payments,
        teaser=teaser,
        revenue=RevenueService(
            config=config,
            db=db,
            bot=bot,
            payments=payments,
        ),
    )

    dispatcher = Dispatcher(storage=MemoryStorage())
    dispatcher["services"] = services
    admin.configure_admin_filter(config.admin_ids)
    dispatcher.include_routers(
        teaser_approval.router, admin.router, membership.router, reviews.router, handlers.router
    )

    app = create_app(services, dispatcher)
    web.run_app(app, host=config.host, port=config.port, print=None)


if __name__ == "__main__":
    main()
