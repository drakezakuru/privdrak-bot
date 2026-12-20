"""Automatic Bitget crypto deposit verification and access granting."""

from __future__ import annotations

import asyncio
import html
import json
import logging
from dataclasses import dataclass
from typing import Any

from aiogram import Bot

from .. import repo
from ..config import Config
from ..db import Database
from ..domain import format_money, format_until, now_ts
from ..i18n import plan_title, t, user_lang
from ..providers import BitgetClient
from .access import AccessService
from .notify import notify_admins

log = logging.getLogger(__name__)

ASSET_DECIMALS = {"BTC": 8, "BNB": 8, "SOL": 8}


@dataclass(frozen=True, slots=True)
class CryptoMatch:
    txid: str
    coin: str
    chain: str
    size: str


class CryptoDepositService:
    """Quote exact crypto amounts and match them against Bitget deposits."""

    def __init__(
        self,
        *,
        config: Config,
        db: Database,
        bot: Bot,
        access: AccessService,
        bitget: BitgetClient,
        payments: Any = None,
    ) -> None:
        self.config = config
        self.db = db
        self.bot = bot
        self.access = access
        self.bitget = bitget
        self.payments = payments

    @staticmethod
    def parse_label(label: str) -> tuple[str, str]:
        parts = label.split()
        coin = parts[0].upper() if parts else ""
        chain = "".join(parts[1:]).upper() or coin
        return coin, chain

    def _wallet_address(self, label: str) -> str:
        raw = getattr(self.config, "manual_crypto_wallets", "")
        if not raw:
            return ""
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return ""
        if not isinstance(data, dict):
            return ""
        return str(data.get(label) or "")

    async def quote(
        self,
        user_id: int,
        plan: Any,
        label: str,
        lang: str,
        price_minor: int | None = None,
    ) -> str:
        """Return the exact amount to send and persist it for auto-matching."""
        coin, chain = self.parse_label(label)
        price = price_minor if price_minor is not None else int(plan["price"])
        rub = format_money(price, str(plan["currency"]))
        rate = getattr(self.config, "cryptopay_rub_per_usdt", None)
        if not rate:
            return t(lang, "crypto_amount_unknown", rub=rub, asset=label)
        usdt = price / 100 / float(rate)
        tag = (int(user_id) + int(plan["id"])) % 9 + 1
        usdt_total = usdt + tag / 100
        if coin == "USDT":
            amount = f"{usdt_total:.2f}"
            display = f"{amount} USDT"
        else:
            try:
                price = await self.bitget.get_price_usdt(coin)
            except Exception:  # noqa: BLE001 - show fallback instead of a broken screen
                log.exception("cannot fetch Bitget price for %s", coin)
                price = None
            if not price:
                return t(lang, "crypto_amount_unknown", rub=rub, asset=label)
            decimals = ASSET_DECIMALS.get(coin, 8)
            amount = f"{usdt_total / price:.{decimals}f}"
            display_amount = amount.rstrip("0").rstrip(".") or "0"
            display = f"{display_amount} {coin}"
        await repo.save_crypto_request(
            self.db,
            user_id=user_id,
            plan_id=int(plan["id"]),
            coin=coin,
            chain=chain,
            amount=amount,
        )
        return display

    async def _find_match(
        self, user_id: int, plan: Any, label: str
    ) -> tuple[CryptoMatch | None, bool]:
        coin, chain = self.parse_label(label)
        request = await repo.get_crypto_request(
            self.db, user_id=user_id, plan_id=int(plan["id"])
        )
        if request is None or str(request["status"]) != "pending":
            return None, False
        if str(request["coin"]) != coin or str(request["chain"]) != chain:
            return None, False
        try:
            amount = float(request["amount"])
        except (TypeError, ValueError):
            return None, False
        if amount <= 0:
            return None, False

        since_ms = max(
            (now_ts() - 86_400) * 1000,
            (int(request["created_at"]) - 600) * 1000,
        )
        decimals = ASSET_DECIMALS.get(coin, 2 if coin == "USDT" else 8)
        tolerance = 0.005 if coin == "USDT" else 2 * 10 ** (-decimals)
        try:
            record = await self.bitget.find_deposit(
                coin=coin,
                chain=chain,
                amount=amount,
                since_ms=since_ms,
                tolerance=tolerance,
            )
        except Exception:  # noqa: BLE001 - keep the request pending
            log.exception("Bitget deposit check failed for %s/%s", coin, chain)
            return None, False
        if record is None:
            return None, False

        address = self._wallet_address(label)
        to_address = str(record.get("toAddress") or "")
        if address and to_address and to_address.lower() != address.lower():
            return None, False
        txid = str(
            record.get("tradeId")
            or record.get("orderId")
            or f"{chain}:{record.get('cTime')}:{record.get('size')}"
        )
        size = str(record.get("size") or amount)
        claimed = await repo.claim_crypto_payment(
            self.db,
            txid=txid,
            user_id=user_id,
            plan_id=int(plan["id"]),
            coin=coin,
            chain=chain,
            amount=size,
        )
        if not claimed:
            return None, True
        await repo.mark_crypto_request_paid(
            self.db, user_id=user_id, plan_id=int(plan["id"])
        )
        return CryptoMatch(txid=txid, coin=coin, chain=chain, size=size), False

    async def check_and_grant(
        self, user_id: int, plan: Any, label: str
    ) -> str:
        request = await repo.get_crypto_request(
            self.db, user_id=user_id, plan_id=int(plan["id"])
        )
        if request is not None and str(request["status"]) == "expired":
            return "expired"
        match, duplicate = await self._find_match(user_id, plan, label)
        if duplicate:
            return "duplicate"
        if match is None:
            return "pending"
        await self._grant(user_id, plan, match)
        return "granted"

    async def _grant(self, user_id: int, plan: Any, match: CryptoMatch) -> None:
        # The quote already included the promo discount, so consume it now.
        await repo.consume_user_promo(self.db, user_id)
        if str(plan["code"]).startswith("key_") and self.payments is not None:
            await self.payments.deliver_key(
                user_id=user_id,
                plan=plan,
                source="bitget",
                amount=match.size,
                currency=match.coin,
            )
            return
        await self.access.grant_manual(
            user_id, int(plan["days"]), admin_id=0
        )
        user = await repo.get_user(self.db, user_id)
        lang = user_lang(user) if user is not None else "ru"
        try:
            await self.bot.send_message(user_id, t(lang, "crypto_paid_found"))
        except Exception:  # noqa: BLE001 - access is already granted
            log.exception("cannot notify crypto buyer %s", user_id)
        until = await repo.access_until(self.db, user_id)
        await notify_admins(
            self.bot,
            self.config.admin_ids,
            "✅ <b>Bitget: депозит подтверждён автоматически</b>\n\n"
            f"👤 <code>{user_id}</code>"
            + (
                f" @{html.escape(str(user['username']))}"
                if user is not None and user["username"]
                else ""
            )
            + f"\n📦 {html.escape(plan_title(plan, 'ru'))}\n"
            f"🌐 {html.escape(match.coin)} · {html.escape(match.chain)}\n"
            f"💰 {html.escape(match.size)} {html.escape(match.coin)}\n"
            f"🧾 <code>{html.escape(match.txid)}</code>\n"
            f"📅 Доступ до {format_until(until)}",
        )

    async def reconcile(self, *, limit: int = 50) -> None:
        """Grant access for deposits that arrived after the quote."""
        ttl = int(getattr(self.config, "crypto_request_ttl_minutes", 60)) * 60
        await repo.expire_crypto_requests(self.db, ttl_seconds=ttl)
        rows = await repo.list_pending_crypto_requests(self.db, limit=limit)
        for row in rows:
            plan = await repo.get_plan(self.db, int(row["plan_id"]))
            if plan is None:
                continue
            coin = str(row["coin"])
            chain = str(row["chain"])
            label = coin if chain == coin else f"{coin} {chain}"
            try:
                await self.check_and_grant(int(row["user_id"]), plan, label)
            except Exception:  # noqa: BLE001 - one request must not stop the pass
                log.exception(
                    "crypto reconcile failed for %s/%s", row["user_id"], plan["id"]
                )
            await asyncio.sleep(0.2)