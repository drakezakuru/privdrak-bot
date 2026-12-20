"""Daily revenue post for the public channel (manual Tribute + member count)."""

from __future__ import annotations

import logging
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest

from .. import repo
from ..config import Config
from ..db import Database
from ..domain import parse_price_to_minor

log = logging.getLogger(__name__)

MSK = ZoneInfo("Europe/Moscow")
TRIBUTE_KEY = "revenue_tribute_minor"
MEMBERS_KEY = "revenue_members"
POST_ID_KEY = "revenue_post_id"
POST_DATE_KEY = "revenue_last_post_date"


def format_rub(amount_minor: int) -> str:
    value = Decimal(int(amount_minor)) / 100
    if value == value.to_integral_value():
        text = f"{int(value):,}".replace(",", " ")
    else:
        text = f"{value:,.2f}".replace(",", " ").replace(".", ",")
    return f"{text} ₽"


def _crypto_rub_minor(rows: object, rate: object) -> int:
    try:
        rub_per_usdt = float(rate or 0)
    except (TypeError, ValueError):
        return 0
    if rub_per_usdt <= 0 or not rows:
        return 0
    usdt = sum(
        float(row["total"])
        for row in rows
        if str(row["coin"]).upper() == "USDT"
    )
    return int(round(usdt * rub_per_usdt * 100))


class RevenueService:
    def __init__(
        self,
        *,
        config: Config,
        db: Database,
        bot: Bot,
        payments: object | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.bot = bot
        self.payments = payments

    async def tribute_minor(self) -> int:
        raw = await repo.get_setting(self.db, TRIBUTE_KEY)
        if raw is not None:
            try:
                return max(0, int(raw))
            except (TypeError, ValueError):
                return 0
        try:
            return parse_price_to_minor(str(self.config.revenue_tribute_rub))
        except (ValueError, ArithmeticError):
            return 0

    async def members(self) -> int:
        raw = await repo.get_setting(self.db, MEMBERS_KEY)
        if raw is None:
            raw = self.config.revenue_members
        try:
            return max(0, int(raw))
        except (TypeError, ValueError):
            return 0

    async def channel_text(self) -> str:
        data = await repo.revenue_report(self.db)
        orders_rub = int(data["rub_minor"])
        crypto_rub = _crypto_rub_minor(
            data.get("crypto_by_coin"),
            getattr(self.config, "cryptopay_rub_per_usdt", None),
        )
        tribute = await self.tribute_minor()
        members = await self.members()
        total = orders_rub + crypto_rub + tribute
        today = datetime.now(MSK).strftime("%d.%m.%Y")

        lines = [
            "💎 <b>Доходы приватного канала</b>",
            f"📅 <i>{today}</i>",
            "",
            f"💵 <b>Всего: {format_rub(total)}</b>",
            "",
            "📊 <b>По платёжкам</b>",
        ]
        providers = data.get("by_provider") or []
        if providers:
            for row in providers:
                provider = str(row["provider"])
                title = (
                    self.payments.provider_title(provider)
                    if self.payments is not None
                    else provider
                )
                lines.append(f"• {title} — {format_rub(int(row['rub_minor']))}")
        else:
            lines.append("• Подписок через бота пока нет")
        if crypto_rub:
            lines.append(f"• Bitget (крипта) — ≈{format_rub(crypto_rub)}")
        if tribute:
            lines.append(f"• Tribute (вручную) — {format_rub(tribute)}")
        lines.extend(
            [
                "",
                f"👥 В приватке: <b>{members}</b> человек",
                f"✅ Оплат: <b>{data['count']}</b> · "
                f"🪙 Переводов: <b>{data['crypto_count']}</b>",
                "",
                "<i>Обновляется раз в день</i>",
            ]
        )
        return "\n".join(lines)

    async def post(self) -> int:
        text = await self.channel_text()
        today = datetime.now(MSK).strftime("%Y-%m-%d")
        channel = self.config.revenue_channel
        raw_id = await repo.get_setting(self.db, POST_ID_KEY)
        if raw_id:
            try:
                await self.bot.edit_message_text(
                    text=text,
                    chat_id=channel,
                    message_id=int(raw_id),
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
                await repo.set_setting(self.db, POST_DATE_KEY, today)
                return int(raw_id)
            except TelegramBadRequest as exc:
                error = str(exc).lower()
                if "message is not modified" in error:
                    await repo.set_setting(self.db, POST_DATE_KEY, today)
                    return int(raw_id)
                gone = any(
                    marker in error
                    for marker in (
                        "not found",
                        "message_id_invalid",
                        "can't be edited",
                        "message to edit",
                    )
                )
                if not gone:
                    log.warning("cannot edit revenue post %s: %s", raw_id, exc)
                    return int(raw_id)
                log.warning("revenue post %s is gone, creating a new one", raw_id)
            except (TypeError, ValueError):
                pass
        message = await self.bot.send_message(
            channel,
            text,
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
        await repo.set_setting(self.db, POST_ID_KEY, str(message.message_id))
        await repo.set_setting(self.db, POST_DATE_KEY, today)
        return int(message.message_id)

    async def maybe_daily_post(self) -> None:
        if not self.config.revenue_channel:
            return
        now = datetime.now(MSK)
        today = now.strftime("%Y-%m-%d")
        if await repo.get_setting(self.db, POST_DATE_KEY) == today:
            return
        has_post = await repo.get_setting(self.db, POST_ID_KEY) is not None
        if has_post and now.hour < int(self.config.revenue_post_hour):
            return
        try:
            message_id = await self.post()
            log.info("revenue post updated: message=%s", message_id)
        except Exception:  # noqa: BLE001 - the loop retries every 10 minutes
            log.exception("revenue post failed")