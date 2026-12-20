from __future__ import annotations

import json
from typing import Any

import aiohttp


class ProviderError(RuntimeError):
    pass


async def default_http_post(
    url: str,
    data: dict[str, Any],
    headers: dict[str, str],
    *,
    timeout: float = 20.0,
) -> dict[str, Any]:
    headers = {
        **headers,
        "Content-Type": "application/json",
        "User-Agent": "tribute-access-bot/0.1",
    }
    client_timeout = aiohttp.ClientTimeout(total=timeout)
    try:
        async with (
            aiohttp.ClientSession(timeout=client_timeout) as session,
            session.post(url, json=data, headers=headers) as response,
        ):
            raw = await response.text()
            if response.status >= 400:
                raise ProviderError(f"provider HTTP {response.status}: {raw[:300]}")
            try:
                parsed = json.loads(raw)
            except ValueError as exc:
                raise ProviderError("provider returned invalid JSON") from exc
            if not isinstance(parsed, dict):
                raise ProviderError("provider returned non-object JSON")
            return parsed
    except TimeoutError as exc:
        raise ProviderError("provider timeout") from exc
    except aiohttp.ClientError as exc:
        raise ProviderError(f"provider connection error: {exc}") from exc
