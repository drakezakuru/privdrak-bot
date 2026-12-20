from __future__ import annotations

import hashlib
import hmac
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

CUSTOMER_PREFIX = "tg:"
_CUSTOMER_RE = re.compile(r"^tg:(\d+)$")

PERIOD_DAYS = {
    "weekly": 7,
    "monthly": 30,
    "quarterly": 90,
    "halfyearly": 180,
    "yearly": 365,
}

CURRENCY_SYMBOLS = {"rub": "₽", "eur": "€", "usd": "$"}


def now_ts() -> int:
    return int(time.time())


def parse_iso_ts(value: str | int | float | None) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.isdigit():
        return int(text)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return int(parsed.timestamp())


def verify_tribute_signature(api_key: str, body: bytes, signature: str | None) -> bool:
    if not signature:
        return False
    expected = hmac.new(api_key.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.strip())


def customer_id_for(user_id: int) -> str:
    return f"{CUSTOMER_PREFIX}{user_id}"


def parse_customer_id(value: str | None) -> int | None:
    if not value:
        return None
    match = _CUSTOMER_RE.match(value.strip())
    return int(match.group(1)) if match else None


def next_entitlement_end(
    *,
    now: int,
    current_end: int = 0,
    days: int | None = None,
    absolute_end: int | None = None,
) -> int:
    """Return the new end of access.

    Absolute end (Tribute's memberExpiresAt) wins; otherwise the paid period is
    appended to the later of now and the current end, so renewals never lose days.
    Duplicate webhooks are harmless because the result only grows.
    """
    current_end = max(current_end or 0, 0)
    if absolute_end is not None:
        return max(current_end, absolute_end)
    if not days:
        raise ValueError("either days or absolute_end is required")
    return max(now, current_end) + days * 86_400


@dataclass(frozen=True, slots=True)
class JoinDecision:
    origin: str
    kick: bool = False
    revoke_link: bool = False


def origin_for_join(
    *,
    bot_id: int,
    creator_id: int | None,
    link_owner_id: int | None,
    joining_user_id: int,
) -> JoinDecision:
    """Decide who owns a new member.

    Only links created by this bot are ours. A link of ours used by someone else
    means the link leaked: kick and revoke it. Links from Tribute/admins are
    external and must never be touched by this bot.
    """
    if creator_id is None:
        return JoinDecision(origin="unknown")
    if creator_id != bot_id:
        return JoinDecision(origin="external")
    if link_owner_id is None:
        # Our link from before the DB existed: stay safe and do not kick.
        return JoinDecision(origin="unknown")
    if link_owner_id != joining_user_id:
        return JoinDecision(origin="unknown", kick=True, revoke_link=True)
    return JoinDecision(origin="bot")


def should_kick(*, origin: str, access_until: int, now: int, grace_seconds: int) -> bool:
    return origin == "bot" and now > access_until + grace_seconds


def is_in_chat_status(status: str) -> bool:
    return status in {"creator", "administrator", "member"}


def format_until(timestamp: int | None) -> str:
    if not timestamp:
        return "—"
    dt = datetime.fromtimestamp(timestamp, tz=UTC)
    return dt.strftime("%d.%m.%Y %H:%M UTC")


def format_money(amount_minor: int, currency: str) -> str:
    value = Decimal(amount_minor) / 100
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return f"{text} {CURRENCY_SYMBOLS.get(currency, currency.upper())}"


def parse_price_to_minor(raw: str) -> int:
    value = Decimal(raw.replace(",", "."))
    if value <= 0:
        raise ValueError("price must be positive")
    return int((value * 100).to_integral_value())
