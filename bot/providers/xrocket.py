from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from .base import ProviderError, default_http_post

HttpPost = Callable[..., Awaitable[dict[str, Any]]]

PAID_STATUSES = {"paid", "completed"}
TERMINAL_STATUSES = {"expired", "cancelled", "canceled", "failed"}


@dataclass(frozen=True, slots=True)
class XRocketEvent:
    invoice_id: str
    order_id: str
    amount: Decimal
    currency: str
    paid: bool
    terminal: bool = False


class XRocketProvider:
    """xRocket Pay API v1: USD/USDT invoices + HMAC-SHA256 signed webhooks.

    Signing scheme (Pay API): headers ``Signature-Version: v1``,
    ``Signature-Timestamp`` (unix ms) and ``Signature`` (hex HMAC-SHA256 of
    ``"{timestamp}.{raw_body}"`` with XROCKET_WEBHOOK_SECRET). Events older or
    newer than 5 minutes are rejected (anti-replay).
    """

    name = "xrocket"
    title = "xRocket"

    def __init__(
        self,
        token: str,
        webhook_secret: str,
        *,
        api_url: str = "https://pay.api.xrocket.exchange",
        http_post: HttpPost = default_http_post,
        tolerance_ms: int = 300_000,
    ) -> None:
        self.token = token
        self.webhook_secret = webhook_secret
        self.api_url = api_url.rstrip("/")
        self.http_post = http_post
        self.tolerance_ms = int(tolerance_ms)

    async def create_invoice(
        self,
        *,
        order_id: int,
        amount_usd: Decimal,
        description: str,
        success_url: str,
        cancel_url: str,
        callback_url: str,
        user_id: int | None = None,
        username: str | None = None,
        expires_in: int = 1800,
    ) -> tuple[str, str]:
        amount = Decimal(str(amount_usd)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if amount < 1 or amount > 1000:
            raise ProviderError("xRocket: amount must be between $1 and $1000")
        payload: dict[str, Any] = {
            "priceAmount": f"{amount:.2f}",
            "priceCurrency": "USDT",
            "numPayments": 1,
            "clientInvoiceId": str(order_id),
            "description": description[:200],
            "callback": {
                "callbackUrl": callback_url,
                "payload": {"order_id": str(order_id)},
            },
            "url": {"successUrl": success_url, "cancelUrl": cancel_url},
            "expiresIn": int(expires_in) * 1000,
        }
        if user_id is not None:
            payload["customer"] = {"id": str(user_id)}
        data: dict[str, Any] = {"order_id": str(order_id)}
        if user_id is not None:
            data["user_id"] = str(user_id)
        if username:
            data["username"] = username
            payload["description"] = f"{payload['description']} · {username}"[:200]
        payload["data"] = data
        response = await self.http_post(
            f"{self.api_url}/api/v1/invoices",
            payload,
            {"Authorization": f"Bearer {self.token}", "Accept": "application/json"},
        )
        if not isinstance(response, dict) or not response.get("id"):
            raise ProviderError("xRocket: invoice creation failed")
        links = response.get("links") if isinstance(response.get("links"), dict) else {}
        pay_url = (
            links.get("telegramBotLink")
            or links.get("telegramMiniAppLink")
            or links.get("webLink")
        )
        if not pay_url:
            raise ProviderError("xRocket: no payment URL in response")
        return str(response["id"]), str(pay_url)

    async def get_invoice(self, invoice_id: str) -> dict[str, Any] | None:
        """Look up an invoice by id via Pay API (used by the pending reconciler)."""
        # Pay API get-invoice endpoint (GET /api/v1/invoices/{id} or query)
        # is not documented consistently; try the common GET forms safely.
        import aiohttp

        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
        }
        urls = (
            f"{self.api_url}/api/v1/invoices/{invoice_id}",
            f"{self.api_url}/api/v1/invoices?id={invoice_id}",
        )
        timeout = aiohttp.ClientTimeout(total=20)
        last_error: Exception | None = None
        for url in urls:
            try:
                async with (
                    aiohttp.ClientSession(timeout=timeout) as session,
                    session.get(url, headers=headers) as response,
                ):
                    raw = await response.text()
                    if response.status >= 400:
                        continue
                    data = json.loads(raw)
                    if isinstance(data, dict):
                        if isinstance(data.get("data"), dict):
                            return data["data"]
                        if isinstance(data.get("invoice"), dict):
                            return data["invoice"]
                        if data.get("id"):
                            return data
            except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
                last_error = exc
                continue
        if last_error is not None:
            raise ProviderError(f"xRocket invoice lookup failed: {last_error}")
        return None

    def verify_webhook(self, raw: bytes, signature: str | None) -> bool:
        """signature is ``version\\ntimestamp\\nhex_signature`` (all three headers)."""
        if not signature or not self.webhook_secret:
            return False
        parts = signature.split("\n")
        if len(parts) < 3:
            return False
        version, timestamp, received = parts[0].strip(), parts[1].strip(), parts[2].strip()
        if version != "v1" or not received or not timestamp.isdigit():
            return False
        try:
            stamp = int(timestamp)
        except ValueError:
            return False
        if stamp <= 0 or abs(int(time.time() * 1000) - stamp) > self.tolerance_ms:
            return False
        expected = hmac.new(
            self.webhook_secret.encode("utf-8"),
            timestamp.encode("ascii") + b"." + bytes(raw),
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, received.lower())

    @staticmethod
    def parse_event(body: Any) -> XRocketEvent | None:
        """Parse an xRocket Pay invoice webhook event.

        Returns None for malformed payloads. Returns an event with empty
        invoice_id and paid=False for unrelated/ignored event types.
        """
        if not isinstance(body, dict):
            return None
        if str(body.get("type") or "") != "invoice":
            return XRocketEvent("", "", Decimal("0"), "", False)
        data = body.get("data")
        if not isinstance(data, dict):
            return None
        invoice = data.get("invoice")
        if not isinstance(invoice, dict):
            return None
        view = str(data.get("event") or "")
        if view not in ("invoice_status_changed", "payment_status_changed"):
            return XRocketEvent("", "", Decimal("0"), "", False)
        invoice_status = str(invoice.get("status") or "").lower()
        payment = data.get("payment") if isinstance(data.get("payment"), dict) else {}
        payment_status = str(payment.get("status") or "").lower()
        order_id = str(invoice.get("clientInvoiceId") or "")
        if not order_id:
            callback = invoice.get("callback")
            if isinstance(callback, dict) and isinstance(callback.get("payload"), dict):
                order_id = str(callback["payload"].get("order_id") or "")
        invoice_id = str(invoice.get("id") or "")
        if not invoice_id:
            return None
        try:
            amount = Decimal(str(invoice.get("priceAmount")))
        except (InvalidOperation, TypeError, ValueError):
            amount = None
        currency = str(invoice.get("priceCurrency") or "").upper()
        paid = invoice_status in PAID_STATUSES
        if paid and (amount is None or amount <= 0):
            # payment_status_changed may arrive without priceAmount: wait for
            # the full invoice_status_changed event instead of crediting blindly.
            return XRocketEvent(invoice_id, order_id, Decimal("0"), currency, False)
        if amount is None:
            amount = Decimal("0")
        terminal = (
            invoice_status in TERMINAL_STATUSES or payment_status in TERMINAL_STATUSES
        )
        return XRocketEvent(
            invoice_id=invoice_id,
            order_id=order_id,
            amount=amount,
            currency=currency,
            paid=paid,
            terminal=terminal,
        )
