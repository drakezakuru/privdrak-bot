from __future__ import annotations

import logging

from aiogram import Bot

log = logging.getLogger(__name__)


async def notify_admins(bot: Bot, admin_ids: frozenset[int], text: str) -> None:
    for admin_id in admin_ids:
        try:
            await bot.send_message(admin_id, text)
        except Exception as exc:  # noqa: BLE001 - an admin may have blocked the bot
            log.warning("cannot notify admin %s: %s", admin_id, exc)
