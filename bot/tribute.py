from __future__ import annotations

import json
import logging
from typing import Any

import aiohttp

log = logging.getLogger(__name__)


class TributeError(RuntimeError):
    def __init__(self, message: str, *, code: str = "", status: int = 0) -> None:
        super().__init__(message)
        self.code = code
        self.status = status

    @property
    def user_message(self) -> str:
        return self.code or "payment_error"


class TributeClient:
    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://tribute.tg/api/v1",
        shop_id: int | None = None,
        timeout: float = 20.0,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._shop_id = shop_id
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._session: aiohttp.ClientSession | None = None

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=self._timeout,
                headers={"Api-Key": self._api_key, "Accept": "application/json"},
            )
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        session = await self._get_session()
        url = f"{self._base_url}{path}"
        try:
            async with session.request(method, url, json=json_body, params=params) as response:
                raw = await response.text()
                if response.status >= 400:
                    code = ""
                    message = raw[:300]
                    try:
                        error = json.loads(raw)
                        code = str(error.get("code", ""))
                        message = str(error.get("message", message))
                    except (ValueError, AttributeError):
                        pass
                    raise TributeError(message, code=code, status=response.status)
                if not raw:
                    return {}
                try:
                    return json.loads(raw)
                except ValueError as exc:
                    raise TributeError("invalid JSON from Tribute", status=response.status) from exc
        except TimeoutError as exc:
            raise TributeError("Tribute API timeout") from exc
        except aiohttp.ClientError as exc:
            raise TributeError(f"Tribute API connection error: {exc}") from exc

    async def create_order(
        self,
        *,
        amount: int,
        currency: str,
        title: str,
        description: str,
        period: str = "onetime",
        customer_id: str,
        stars_amount: int | None = None,
        preferred_payment_methods: list[str] | None = None,
        success_url: str | None = None,
        fail_url: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "amount": amount,
            "currency": currency,
            "title": title[:100],
            "description": description[:300],
            "period": period,
            "customerId": customer_id,
        }
        if self._shop_id is not None:
            body["shopId"] = self._shop_id
        if stars_amount:
            body["starsAmount"] = stars_amount
        if preferred_payment_methods:
            body["preferredPaymentMethods"] = [
                {"type": method} for method in preferred_payment_methods
            ]
        if success_url:
            body["successUrl"] = success_url
        if fail_url:
            body["failUrl"] = fail_url

        return await self._request("POST", "/shop/orders", json_body=body)

    async def get_order(self, order_uuid: str) -> dict[str, Any]:
        return await self._request("GET", f"/shop/orders/{order_uuid}")

    async def cancel_order(self, order_uuid: str) -> dict[str, Any]:
        return await self._request("POST", f"/shop/orders/{order_uuid}/cancel")
