"""Payment providers: CryptoBot (Crypto Pay), Lolz (LZT Market) and xRocket Pay.

Invoices are created by the provider, and webhooks are verified with the
provider's signature before any access is granted.
"""

from __future__ import annotations

from .base import ProviderError, default_http_post
from .bitget import BitgetClient
from .cryptobot import CryptoBotProvider
from .lolz import LolzProvider
from .xrocket import XRocketProvider

__all__ = [
    "BitgetClient",
    "CryptoBotProvider",
    "LolzProvider",
    "ProviderError",
    "XRocketProvider",
    "default_http_post",
]
