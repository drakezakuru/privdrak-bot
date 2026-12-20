from __future__ import annotations

import hmac
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from .base import ProviderError, default_http_post

HttpPost = Callable[..., Awaitable[dict[str, Any]]]


@dataclass(frozen=True, slots=True)
class LolzEvent:
    invoice_id: str
    order_id: str
    amount: Decimal
    currency: str
    paid: bool


class LolzProvider:
    """LZT Market invoices: POST /invoice + `x-secret-key` webhook header.

    Keys: LOLZ_TOKEN (Bearer, invoice scope), LOLZ_MERCHANT_ID and
    LOLZ_MERCHANT_SECRET (the value of the x-secret-key header). The secret is
    compared as-is, not as an HMAC of the body.
    """

    name = "lolz"
    title = "Lolz"
    credential_webhook_header = "x-secret-key"

    def __init__(
        self,
        token: str,
        merchant_id: str,
        merchant_secret: str,
        *,
        api_url: str = "https://api.lzt.market",
        http_post: HttpPost = default_http_post,
    ) -> None:
        self.token = token
        self.merchant_id = merchant_id
        self.merchant_secret = merchant_secret
        self.api_url = api_url.rstrip("/")
        self.http_post = http_post

    async def create_invoice(
        self,
        *,
        order_id: int,
        amount: Decimal,
        currency: str,
        description: str,
        success_url: str,
        callback_url: str,
        lifetime: int = 1800,
    ) -> tuple[str, str]:
        try:
            merchant = int(self.merchant_id)
        except (TypeError, ValueError) as exc:
            raise ProviderError("Lolz: LOLZ_MERCHANT_ID must be an integer") from exc

        body: dict[str, Any] = {
            "currency": currency.lower(),
            "amount": float(f"{amount:.2f}"),
            "payment_id": str(order_id),
            "comment": description[:200],
            "merchant_id": merchant,
            "url_success": success_url,
            "lifetime": lifetime,
        }
        if callback_url:
            body["url_callback"] = callback_url

        response = await self.http_post(
            f"{self.api_url}/invoice",
            body,
            {"Authorization": f"Bearer {self.token}"},
        )
        invoice = response.get("invoice") if isinstance(response, dict) else None
        if not isinstance(invoice, dict) or not invoice.get("url") or not invoice.get("invoice_id"):
            raise ProviderError("Lolz: invoice creation failed")
        return str(invoice["invoice_id"]), str(invoice["url"])

    def verify_webhook(self, _raw: bytes, signature: str | None) -> bool:
        if not signature or not self.merchant_secret:
            return False
        return hmac.compare_digest(
            signature.strip().encode(), self.merchant_secret.encode()
        )

    @staticmethod
    def parse_event(body: Any) -> LolzEvent | None:
        if not isinstance(body, dict) or "invoice_id" not in body:
            return None
        try:
            amount = Decimal(str(body.get("amount")))
        except (InvalidOperation, TypeError, ValueError):
            return None
        order_id = body.get("payment_id")
        invoice_id = body.get("invoice_id")
        if order_id is None or invoice_id is None or not amount.is_finite() or amount <= 0:
            return None
        currency = body.get("currency")
        return LolzEvent(
            invoice_id=str(invoice_id),
            order_id=str(order_id),
            amount=amount,
            currency=str(currency or "").upper(),
            paid=body.get("status") == "paid" and not body.get("is_test"),
        )
