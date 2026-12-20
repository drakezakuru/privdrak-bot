"""Admin approval buttons for teaser drafts."""

from __future__ import annotations

import html
import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from .. import repo
from ..services.container import Services

log = logging.getLogger(__name__)
router = Router(name="teaser_approval")


class TeaserEdit(StatesGroup):
    waiting_text = State()


async def _edit(callback: CallbackQuery, text: str, markup=None) -> None:
    if callback.message is None:
        return
    try:
        await callback.message.edit_text(
            text, reply_markup=markup, parse_mode="HTML"
        )
    except Exception:  # noqa: BLE001 - the draft is more important than the DM edit
        log.exception("cannot edit teaser approval message")


@router.callback_query(F.data.startswith("teaser:edit:"))
async def teaser_edit(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    if callback.from_user.id not in services.config.admin_ids:
        await callback.answer("Нет доступа", show_alert=True)
        return
    if services.teaser is None:
        await callback.answer("Тизер выключен", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 3 or not parts[2].isdigit():
        await callback.answer("Некорректная кнопка", show_alert=True)
        return
    draft_id = int(parts[2])
    draft = await repo.get_teaser_draft(services.db, draft_id)
    if draft is None or draft["status"] != "pending":
        await callback.answer("Черновик уже обработан", show_alert=True)
        return

    await state.set_state(TeaserEdit.waiting_text)
    await state.update_data(teaser_draft_id=draft_id)
    await callback.answer("Опиши правку")
    await _edit(
        callback,
        f"✏️ <b>Что поправить в черновике #{draft_id}?</b>\n\n"
        "Опиши правку словами, весь пост присылать не нужно. Например:\n"
        "• «убери цену»\n"
        "• «замени Kaggle на GPU T4»\n"
        "• «сократи до 4 строк»\n\n"
        "Отмена: /cancel\n\n"
        f"Текущий текст:\n\n{draft['text']}",
    )


@router.message(TeaserEdit.waiting_text, F.chat.type == "private")
async def teaser_edit_text(
    message: Message, state: FSMContext, services: Services
) -> None:
    if not message.from_user or message.from_user.id not in services.config.admin_ids:
        return
    data = await state.get_data()
    draft_id = data.get("teaser_draft_id")
    if not draft_id:
        await state.clear()
        return
    text = (message.text or "").strip()
    if text == "/cancel":
        await state.clear()
        await message.answer("Исправление отменено.")
        return
    if not text:
        await message.answer("Опиши правку обычным сообщением.")
        return

    new_text = await services.teaser.revise_draft(int(draft_id), text)
    if new_text is None:
        await message.answer(
            "Не смог применить правку. Опиши её иначе или попробуй ещё раз."
        )
        return

    await state.clear()
    preview = f"🧩 <b>Тизер на одобрение</b> (исправлен)\n\n{new_text}"
    markup = services.teaser.approval_markup(int(draft_id))
    try:
        await message.answer(preview, reply_markup=markup, parse_mode="HTML")
    except TelegramBadRequest:
        escaped = html.escape(new_text)
        await repo.update_teaser_draft_text(services.db, int(draft_id), escaped)
        await message.answer(
            f"🧩 <b>Тизер на одобрение</b> (исправлен, теги экранированы)\n\n{escaped}",
            reply_markup=markup,
            parse_mode="HTML",
        )


@router.callback_query(F.data.startswith("teaser:"))
async def teaser_action(callback: CallbackQuery, services: Services) -> None:
    if callback.from_user.id not in services.config.admin_ids:
        await callback.answer("Нет доступа", show_alert=True)
        return
    if services.teaser is None:
        await callback.answer("Тизер выключен", show_alert=True)
        return

    parts = (callback.data or "").split(":")
    if len(parts) != 3 or not parts[2].isdigit():
        await callback.answer("Некорректная кнопка", show_alert=True)
        return
    action, draft_id = parts[1], int(parts[2])

    draft = await repo.get_teaser_draft(services.db, draft_id)
    if draft is None:
        await callback.answer("Черновик не найден", show_alert=True)
        await _edit(callback, "⚠️ Черновик не найден.")
        return
    if draft["status"] != "pending":
        await callback.answer("Уже обработано")
        await _edit(callback, f"ℹ️ Этот тизер уже {draft['status']}.")
        return

    if action == "approve":
        published = await services.teaser.publish_draft(
            draft_id, approved_by=callback.from_user.id
        )
        if not published:
            await callback.answer("Не смог опубликовать, смотри лог", show_alert=True)
            return
        await callback.answer("Опубликовано")
        await _edit(callback, f"✅ <b>Опубликовано</b>\n\n{draft['text']}")
        return

    if action == "skip":
        skipped = await services.teaser.skip_draft(draft_id)
        if not skipped:
            await callback.answer("Уже обработано")
            return
        await callback.answer("Пропущено")
        await _edit(callback, f"❌ <b>Пропущено</b>\n\n{draft['text']}")
        return

    if action == "regen":
        new_text = await services.teaser.regenerate_draft(draft_id)
        if new_text is None:
            await callback.answer("Уже обработано")
            return
        await callback.answer("Перегенерировал")
        await _edit(
            callback,
            f"🧩 <b>Тизер на одобрение</b> (обновлён)\n\n{new_text}",
            services.teaser.approval_markup(draft_id),
        )
        return

    await callback.answer("Неизвестное действие", show_alert=True)