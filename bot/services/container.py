from __future__ import annotations

from dataclasses import dataclass

from aiogram import Bot

from ..config import Config
from ..db import Database
from ..providers import BitgetClient, CryptoBotProvider, LolzProvider, XRocketProvider
from ..tribute import TributeClient
from .access import AccessService
from .crypto import CryptoDepositService
from .payments import PaymentService
from .revenue import RevenueService
from .teaser import TeaserService


@dataclass(frozen=True, slots=True)
class Services:
    config: Config
    db: Database
    bot: Bot
    tribute: TributeClient | None
    cryptobot: CryptoBotProvider | None
    lolz: LolzProvider | None
    access: AccessService
    payments: PaymentService
    xrocket: XRocketProvider | None = None
    teaser: TeaserService | None = None
    bitget: BitgetClient | None = None
    crypto: CryptoDepositService | None = None
    revenue: RevenueService | None = None
