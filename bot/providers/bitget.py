"""Read-only Bitget client used only to verify crypto deposits."""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
from urllib.parse import urlencode

import aiohttp

from .base import ProviderError


class BitgetClient:
    """HMAC-signed client for Bitget spot wallet endpoints."""

    BASE_URL = "https://api.bitget.com"

    def __init__(
        self,
        *,
        api_key: str,
        api_secret: str,
        passphrase: str,
        timeout: float = 15.0,
    ) -> None:
        self.api_key = api_key
        self.api_secret = api_secret
        self.passphrase = passphrase
        self.timeout = timeout
        self._price_cache: dict[str, tuple[float, float]] = {}

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.api_secret and self.passphrase)

    def _sign(self, timestamp: str, path: str, query: str) -> str:
        payload = timestamp + "GET" + path + (f"?{query}" if query else "")
        digest = hmac.new(
            self.api_secret.encode(),
            payload.encode(),
            hashlib.sha256,
        ).digest()
        return base64.b64encode(digest).decode()

    async def _get(self, path: str, params: dict[str, str]) -> object:
        query = urlencode(params)
        timestamp = str(int(time.time() * 1000))
        headers = {
            "ACCESS-KEY": self.api_key,
            "ACCESS-SIGN": self._sign(timestamp, path, query),
            "ACCESS-TIMESTAMP": timestamp,
            "ACCESS-PASSPHRASE": self.passphrase,
            "Content-Type": "application/json",
            "locale": "en-US",
        }
        timeout = aiohttp.ClientTimeout(total=self.timeout, connect=5)
        async with aiohttp.ClientSession(timeout=timeout) as session, session.get(
            self.BASE_URL + path + (f"?{query}" if query else ""),
            headers=headers,
        ) as response:
            data = await response.json(content_type=None)
        if not isinstance(data, dict) or str(data.get("code")) != "00000":
            message = data.get("msg") if isinstance(data, dict) else ""
            raise ProviderError(f"Bitget API error: {message or data}")
        return data.get("data")

    async def get_deposit_address(self, coin: str, chain: str) -> str | None:
        data = await self._get(
            "/api/v2/spot/wallet/deposit-address",
            {"coin": coin.upper(), "chain": chain.upper()},
        )
        if isinstance(data, list) and data:
            data = data[0]
        if isinstance(data, dict):
            address = data.get("address")
            return str(address) if address else None
        return None

    async def get_price_usdt(self, coin: str) -> float | None:
        coin = coin.upper()
        cached = self._price_cache.get(coin)
        now = time.time()
        if cached is not None and now - cached[1] < 60:
            return cached[0]
        data = await self._get(
            "/api/v2/spot/market/tickers", {"symbol": f"{coin}USDT"}
        )
        if isinstance(data, list) and data:
            data = data[0]
        if not isinstance(data, dict):
            return None
        try:
            price = float(data.get("lastPr") or 0)
        except (TypeError, ValueError):
            return None
        if price <= 0:
            return None
        self._price_cache[coin] = (price, now)
        return price

    async def get_deposit_records(
        self,
        *,
        coin: str,
        chain: str,
        since_ms: int,
        limit: int = 100,
    ) -> list[dict]:
        now_ms = int(time.time() * 1000)
        data = await self._get(
            "/api/v2/spot/wallet/deposit-records",
            {
                "coin": coin.upper(),
                "chain": chain.upper(),
                "startTime": str(max(0, since_ms)),
                "endTime": str(now_ms),
                "limit": str(max(1, min(limit, 100))),
            },
        )
        if isinstance(data, dict):
            data = data.get("items") or data.get("records") or []
        if not isinstance(data, list):
            return []
        return [item for item in data if isinstance(item, dict)]

    async def find_deposit(
        self,
        *,
        coin: str,
        chain: str,
        amount: float,
        since_ms: int,
        tolerance: float = 0.005,
    ) -> dict | None:
        records = await self.get_deposit_records(
            coin=coin, chain=chain, since_ms=since_ms
        )
        best: dict | None = None
        best_time = 0
        for record in records:
            if str(record.get("status") or "").lower() != "success":
                continue
            if str(record.get("coin") or "").upper() != coin.upper():
                continue
            if str(record.get("chain") or "").upper() != chain.upper():
                continue
            try:
                size = float(record.get("size") or 0)
                created = int(record.get("cTime") or 0)
            except (TypeError, ValueError):
                continue
            if created < since_ms or abs(size - amount) > tolerance:
                continue
            if created > best_time:
                best = record
                best_time = created
        return best