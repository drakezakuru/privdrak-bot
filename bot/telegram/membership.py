"""Channel membership updates."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import ChatJoinRequest, ChatMemberUpdated, Message

from ..services.container import Services
from ..services.notify import notify_admins

log = logging.getLogger(__name__)
router = Router(name="membership")


@router.chat_member()
async def chat_member(event: ChatMemberUpdated, services: Services) -> None:
    await services.access.handle_chat_member(event)


@router.chat_join_request()
async def chat_join_request(event: ChatJoinRequest, services: Services) -> None:
    await services.access.handle_join_request(event)


@router.my_chat_member()
async def my_chat_member(event: ChatMemberUpdated, services: Services) -> None:
    if event.chat.id != services.config.channel_id:
        return
    if event.new_chat_member.status in {"left", "kicked"}:
        await notify_admins(
            services.bot,
            services.config.admin_ids,
            "🚨 Бот удалён из канала или потерял доступ. "
            "Выдача ссылок и кики работать не будут.",
        )


@router.channel_post()
async def channel_post(message: Message, services: Services) -> None:
    if services.teaser is not None:
        await services.teaser.handle_channel_post(message)


@router.edited_message(F.chat.type.in_({"group", "supergroup"}))
async def edited_source_group_message(message: Message, services: Services) -> None:
    if services.teaser is not None:
        await services.teaser.handle_group_message(message)


@router.edited_channel_post()
async def edited_channel_post(message: Message, services: Services) -> None:
    if services.teaser is not None:
        await services.teaser.handle_channel_post(message)


@router.message(Command("ingest"))
async def ingest_source_message(message: Message, services: Services) -> None:
    """Admin fallback: reply /ingest to a post that the bot missed or could not read."""
    if message.chat.id != services.config.teaser_source_id:
        return
    if not message.from_user or message.from_user.id not in services.config.admin_ids:
        return
    if services.teaser is None:
        return
    target = message.reply_to_message
    if target is None:
        await message.reply(
            "Ответь командой /ingest на пост, который нужно разобрать."
        )
        return
    try:
        published = await services.teaser.ingest_message(target)
    except Exception:  # noqa: BLE001 - admin command must answer, not crash the bot
        log.exception("teaser ingest failed")
        await message.reply("Не смог разобрать сообщение, смотри лог.")
        return
    if published:
        await message.reply("✅ Тизер опубликован.")
    else:
        await message.reply("Не нашёл ключ/абуз или тизер уже опубликован.")


@router.message(F.chat.type.in_({"group", "supergroup"}))
async def source_group_message(message: Message, services: Services) -> None:
    """Private forum/supergroup: only the configured source chat is mirrored to the teaser."""
    if services.teaser is not None:
        await services.teaser.handle_group_message(message)
