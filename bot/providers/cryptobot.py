from __future__ import annotations

import hashlib
import hmac
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from .base import ProviderError, default_http_post

HttpPost = Callable[..., Awaitable[dict[str, Any]]]


@dataclass(frozen=True, slots=True)
class CryptoBotEvent:
    invoice_id: str
    order_id: str
    amount: Decimal
    asset: str
    paid: bool


class CryptoBotProvider:
    """Crypto Pay (@CryptoBot): createInvoice + HMAC-SHA256 webhooks.

    Webhook secret is sha256(api_token) as raw bytes; the signature header is
    `crypto-pay-api-signature` and contains a hex HMAC of the raw request body.
    """

    name = "cryptobot"
    title = "CryptoBot"
    credential_webhook_header = "crypto-pay-api-signature"

    def __init__(
        self,
        token: str,
        *,
        asset: str = "USDT",
        api_url: str = "https://pay.crypt.bot/api",
        http_post: HttpPost = default_http_post,
    ) -> None:
        self.token = token
        self.asset = asset.upper()
        self.api_url = api_url.rstrip("/")
        self.http_post = http_post
        self._webhook_secret = hashlib.sha256(token.encode()).digest()

    async def create_invoice(
        self,
        *,
        order_id: int,
        amount: Decimal,
        description: str,
        expires_in: int = 1800,
    ) -> tuple[str, str]:
        response = await self.http_post(
            f"{self.api_url}/createInvoice",
            {
                "currency_type": "crypto",
                "asset": self.asset,
                "amount": f"{amount:.2f}",
                "description": description[:1024],
                "payload": str(order_id),
                "expires_in": expires_in,
            },
            {"Crypto-Pay-API-Token": self.token},
        )
        result = response.get("result") or {}
        if not response.get("ok") or not result.get("invoice_id"):
            raise ProviderError("CryptoBot: invoice creation failed")
        pay_url = result.get("bot_invoice_url") or result.get("mini_app_invoice_url")
        if not pay_url:
            raise ProviderError("CryptoBot: invoice has no payment URL")
        return str(result["invoice_id"]), str(pay_url)

    async def get_invoice(self, invoice_id: str) -> dict[str, Any] | None:
        response = await self.http_post(
            f"{self.api_url}/getInvoices",
            {"invoice_ids": [str(invoice_id)]},
            {"Crypto-Pay-API-Token": self.token},
        )
        result = response.get("result") or {}
        items = result.get("items") if isinstance(result, dict) else None
        if not response.get("ok") or not isinstance(items, list) or not items:
            return None
        return items[0] if isinstance(items[0], dict) else None

    def verify_webhook(self, raw: bytes, signature: str | None) -> bool:
        if not signature:
            return False
        expected = hmac.new(self._webhook_secret, raw, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature.strip())

    @staticmethod
    def parse_event(body: Any) -> CryptoBotEvent | None:
        if not isinstance(body, dict):
            return None
        obj = body.get("payload")
        if not isinstance(obj, dict):
            return None
        try:
            amount = Decimal(str(obj.get("amount")))
        except (InvalidOperation, TypeError, ValueError):
            return None
        invoice_id = obj.get("invoice_id")
        order_id = obj.get("payload")
        if invoice_id is None or order_id is None or not amount.is_finite() or amount <= 0:
            return None
        return CryptoBotEvent(
            invoice_id=str(invoice_id),
            order_id=str(order_id),
            amount=amount,
            asset=str(obj.get("asset") or "").upper(),
            paid=obj.get("status") == "paid",
        )
