"""Admin commands, colored admin dashboard, provider stats, and premium emoji controls."""

from __future__ import annotations

import asyncio
import html
import logging
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from .. import repo, ui
from ..domain import format_money, format_until, now_ts, parse_price_to_minor
from ..services.container import Services
from ..services.revenue import format_rub
from ..tribute import TributeError

log = logging.getLogger(__name__)
router = Router(name="admin")

PERIODS = {"onetime", "weekly", "monthly", "quarterly", "halfyearly", "yearly"}


class AdminKeyStates(StatesGroup):
    title = State()
    price = State()
    currency = State()
    description = State()
    secret = State()
    confirm = State()
    edit = State()


class AdminTeaserStates(StatesGroup):
    balance = State()


class AdminUserStates(StatesGroup):
    grant_id = State()
    grant_days = State()
    revoke_id = State()
    check_id = State()


class AdminPromoStates(StatesGroup):
    code = State()
    value = State()


class AdminPlanStates(StatesGroup):
    code = State()
    title = State()
    title_en = State()
    days = State()
    price = State()


def configure_admin_filter(admin_ids: frozenset[int]) -> None:
    router.message.filter(F.from_user.id.in_(admin_ids), F.chat.type == "private")
    router.callback_query.filter(F.from_user.id.in_(admin_ids))


async def admin_menu(services: Services) -> InlineKeyboardMarkup:
    pe_enabled, pe_pack = await ui.get_ui_prefs(services.db)
    pe_text = "💎 Эмодзи: ВКЛ" if pe_enabled else "🚫 Эмодзи: ВЫКЛ"
    pe_style = "success" if pe_enabled else "danger"
    next_pack = "2" if pe_pack == "1" else "1"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📊 Статистика",
                    callback_data="admin:stats",
                    style="primary",
                ),
                InlineKeyboardButton(
                    text="💰 Доходы",
                    callback_data="admin:revenue",
                    style="success",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🔑 Ключи",
                    callback_data="admin:keys",
                    style="primary",
                ),
                InlineKeyboardButton(
                    text="📋 Тарифы",
                    callback_data="admin:plans",
                    style="primary",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🎟 Промокоды",
                    callback_data="admin:promos",
                    style="primary",
                ),
                InlineKeyboardButton(
                    text="📣 Тизер",
                    callback_data="admin:teaser",
                    style="primary",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="👤 Пользователи",
                    callback_data="admin:users",
                    style="primary",
                ),
                InlineKeyboardButton(
                    text="💳 Провайдеры",
                    callback_data="admin:providers",
                    style="primary",
                ),
            ],
            [InlineKeyboardButton(text="💬 Заявки на отзывы", callback_data="rv:queue:0")],
            [
                InlineKeyboardButton(
                    text="🔄 Синхронизация",
                    callback_data="admin:sync",
                    style="success",
                ),
                InlineKeyboardButton(
                    text="🧹 Просроченные",
                    callback_data="admin:kick_expired",
                    style="danger",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=pe_text,
                    callback_data="admin:pe:toggle",
                    style=pe_style,
                ),
                InlineKeyboardButton(
                    text=f"🎁 Пак #{pe_pack} → #{next_pack}",
                    callback_data=f"admin:pack:{next_pack}",
                    style="primary",
                ),
            ],
            [InlineKeyboardButton(text="⬅️ В главное меню", callback_data="menu")],
        ]
    )


def _key_price(offer) -> str:
    price = str(offer["price"])
    currency = str(offer["currency"] or "USD").upper()
    return f"${price}" if currency == "USD" else f"{price} {currency}"


def _key_card_text(offer) -> str:
    title = html.escape(str(offer["title"]))
    desc = html.escape(str(offer["description"] or ""))
    price = html.escape(_key_price(offer))
    payments = html.escape(str(offer["payments"] or "—"))
    status = "✅ активен" if offer["active"] else "⛔ скрыт"
    autodelivery = "вкл" if str(offer["secret"] or "").strip() else "выкл (вручную)"
    lines = [f"🔑 <b>{title}</b>", "", f"💰 Цена: <b>{price}</b>", f"💳 Оплата: {payments}"]
    if desc:
        lines.extend(["", f"📝 {desc}"])
    lines.extend(["", f"📌 Статус: {status} · ⚡ Автовыдача: {autodelivery}"])
    return "\n".join(lines)


def _key_card_keyboard(offer, *, back: str = "admin:keys") -> InlineKeyboardMarkup:
    offer_id = int(offer["id"])
    toggle_text = "🗑 Скрыть" if offer["active"] else "👁 Показать"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✏️ Название",
                    callback_data=f"admin:key:edit:title:{offer_id}",
                ),
                InlineKeyboardButton(
                    text="💰 Цена",
                    callback_data=f"admin:key:edit:price:{offer_id}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="📝 Описание",
                    callback_data=f"admin:key:edit:desc:{offer_id}",
                ),
                InlineKeyboardButton(
                    text="🔑 Секрет",
                    callback_data=f"admin:key:edit:secret:{offer_id}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🌐 EN title",
                    callback_data=f"admin:key:edit:title_en:{offer_id}",
                ),
                InlineKeyboardButton(
                    text="🌐 EN desc",
                    callback_data=f"admin:key:edit:desc_en:{offer_id}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=toggle_text,
                    callback_data=f"admin:key:toggle:{offer_id}",
                    style="danger" if offer["active"] else "success",
                )
            ],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data=back)],
        ]
    )


def _fsm_cancel(back: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="❌ Отмена", callback_data=back)]
        ]
    )


def _currency_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="USD", callback_data="admin:key:cur:USD"),
                InlineKeyboardButton(text="RUB", callback_data="admin:key:cur:RUB"),
            ],
            [
                InlineKeyboardButton(text="UAH", callback_data="admin:key:cur:UAH"),
                InlineKeyboardButton(text="EUR", callback_data="admin:key:cur:EUR"),
            ],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="admin:keys")],
        ]
    )


def _desc_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Пропустить", callback_data="admin:key:skipdesc")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="admin:keys")],
        ]
    )


async def _keys_text(services: Services, *, hidden: bool = False) -> str:
    offers = await repo.list_key_offers(services.db, active_only=False)
    active = sum(1 for offer in offers if offer["active"])
    hidden_count = len(offers) - active
    if hidden:
        return (
            "🔑 <b>Скрытые ключи</b>\n\n"
            f"Скрытых: <b>{hidden_count}</b>\n\n"
            "Нажми на товар, чтобы показать или изменить."
        )
    return (
        "🔑 <b>Управление ключами</b>\n\n"
        f"Активных: <b>{active}</b> · Скрытых: <b>{hidden_count}</b>\n\n"
        "Выбери товар или добавь новый."
    )


async def _keys_keyboard(
    services: Services, *, hidden: bool = False
) -> InlineKeyboardMarkup:
    all_offers = await repo.list_key_offers(services.db, active_only=False)
    offers = [
        offer for offer in all_offers if bool(offer["active"]) != hidden
    ]
    rows = []
    for offer in offers:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"#{offer['id']} · {str(offer['title'])[:28]} — {_key_price(offer)}",
                    callback_data=f"admin:key:view:{offer['id']}",
                    style="primary",
                )
            ]
        )
    if not hidden:
        rows.append(
            [
                InlineKeyboardButton(
                    text="➕ Добавить ключ",
                    callback_data="admin:key:add",
                    style="success",
                )
            ]
        )
        hidden_count = await repo.count_key_offers(
            services.db, active_only=False
        ) - await repo.count_key_offers(services.db)
        if hidden_count > 0:
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"👁 Скрытые ({hidden_count})",
                        callback_data="admin:key:hidden",
                    )
                ]
            )
    rows.append(
        [
            InlineKeyboardButton(
                text="⬅️ Назад",
                callback_data="admin:keys" if hidden else "admin:stats",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _show_keys(
    target: CallbackQuery | Message,
    services: Services,
    *,
    hidden: bool = False,
    edit: bool = False,
) -> None:
    await ui.reply_ui(
        target,
        await _keys_text(services, hidden=hidden),
        await _keys_keyboard(services, hidden=hidden),
        db=services.db,
        edit=edit,
    )


@router.callback_query(F.data == "admin:keys")
async def keys_callback(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    await state.clear()
    await _show_keys(callback, services, edit=True)
    await callback.answer()


@router.callback_query(F.data == "admin:key:hidden")
async def hidden_keys_callback(
    callback: CallbackQuery, services: Services
) -> None:
    await _show_keys(callback, services, hidden=True, edit=True)
    await callback.answer()


@router.callback_query(F.data.startswith("admin:key:view:"))
async def key_view_callback(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    await state.clear()
    try:
        offer_id = int(callback.data.split(":")[3])
    except (IndexError, ValueError):
        await callback.answer("Некорректный ключ", show_alert=True)
        return
    offer = await repo.get_key_offer(services.db, offer_id)
    if offer is None:
        await callback.answer("Ключ не найден", show_alert=True)
        return
    back = "admin:keys" if offer["active"] else "admin:key:hidden"
    await ui.reply_ui(
        callback,
        _key_card_text(offer),
        _key_card_keyboard(offer, back=back),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:key:toggle:"))
async def key_toggle_callback(
    callback: CallbackQuery, services: Services
) -> None:
    try:
        offer_id = int(callback.data.split(":")[3])
    except (IndexError, ValueError):
        await callback.answer("Некорректный ключ", show_alert=True)
        return
    offer = await repo.get_key_offer(services.db, offer_id)
    if offer is None:
        await callback.answer("Ключ не найден", show_alert=True)
        return
    if offer["active"]:
        await repo.deactivate_key_offer(services.db, offer_id)
        message = "Ключ скрыт"
    else:
        await repo.activate_key_offer(services.db, offer_id)
        message = "Ключ показан"
    updated = await repo.get_key_offer(services.db, offer_id)
    if updated is None:
        await callback.answer("Ключ не найден", show_alert=True)
        return
    await ui.reply_ui(
        callback,
        _key_card_text(updated),
        _key_card_keyboard(updated),
        db=services.db,
        edit=True,
    )
    await callback.answer(message)


@router.callback_query(F.data == "admin:key:add")
async def key_add_start(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    await state.clear()
    await state.set_state(AdminKeyStates.title)
    await ui.reply_ui(
        callback,
        "➕ <b>Новый ключ</b>\n\n"
        "Шаг 1/4. Название товара, например <code>Azure GPT API</code>:",
        _fsm_cancel("admin:keys"),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.message(AdminKeyStates.title)
async def key_add_title(
    message: Message, state: FSMContext, services: Services
) -> None:
    title = (message.text or "").strip()
    if len(title) < 2:
        await ui.reply_ui(
            message,
            "❌ Название слишком короткое. Напиши ещё раз:",
            _fsm_cancel("admin:keys"),
            db=services.db,
        )
        return
    await state.update_data(title=title[:120])
    await state.set_state(AdminKeyStates.price)
    await ui.reply_ui(
        message,
        "Шаг 2/4. Цена числом, например <code>15</code>:",
        _fsm_cancel("admin:keys"),
        db=services.db,
    )


@router.message(AdminKeyStates.price)
async def key_add_price(
    message: Message, state: FSMContext, services: Services
) -> None:
    raw = (message.text or "").strip().replace(",", ".")
    try:
        value = float(raw)
    except ValueError:
        value = 0
    if value <= 0:
        await ui.reply_ui(
            message,
            "❌ Цена должна быть положительным числом. Напиши ещё раз:",
            _fsm_cancel("admin:keys"),
            db=services.db,
        )
        return
    await state.update_data(price=raw)
    await state.set_state(AdminKeyStates.currency)
    await ui.reply_ui(
        message,
        "Шаг 3/4. Выбери валюту:",
        _currency_keyboard(),
        db=services.db,
    )


@router.callback_query(F.data.startswith("admin:key:cur:"))
async def key_add_currency(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    currency = callback.data.split(":")[3].upper()
    if len(currency) != 3 or not currency.isalpha():
        await callback.answer("Некорректная валюта", show_alert=True)
        return
    await state.update_data(currency=currency)
    await state.set_state(AdminKeyStates.description)
    await ui.reply_ui(
        callback,
        "Шаг 4/4. Описание товара. Можно пропустить:",
        _desc_keyboard(),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.message(AdminKeyStates.currency)
async def key_add_currency_text(
    message: Message, state: FSMContext, services: Services
) -> None:
    currency = (message.text or "").strip().upper()
    if len(currency) != 3 or not currency.isalpha():
        await ui.reply_ui(
            message,
            "❌ Валюта — три буквы, например <code>USD</code>. Напиши ещё раз:",
            _fsm_cancel("admin:keys"),
            db=services.db,
        )
        return
    await state.update_data(currency=currency)
    await state.set_state(AdminKeyStates.description)
    await ui.reply_ui(
        message,
        "Шаг 4/4. Описание товара. Можно пропустить:",
        _desc_keyboard(),
        db=services.db,
    )


async def _key_confirm(
    target: CallbackQuery | Message,
    state: FSMContext,
    services: Services,
    *,
    edit: bool = False,
) -> None:
    data = await state.get_data()
    await state.set_state(AdminKeyStates.confirm)
    secret = str(data.get("secret") or "")
    text = (
        "🔑 <b>Проверь карточку</b>\n\n"
        f"Название: <b>{html.escape(str(data.get('title', '—')))}</b>\n"
        f"Цена: <b>{html.escape(str(data.get('price', '—')))} "
        f"{html.escape(str(data.get('currency', 'USD')))}</b>\n"
        f"Описание: {html.escape(str(data.get('description') or '—'))}\n"
        f"⚡ Автовыдача: {'включена' if secret else 'выключена (вручную)'}"
    )
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Сохранить",
                    callback_data="admin:key:save",
                    style="success",
                )
            ],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="admin:keys")],
        ]
    )
    await ui.reply_ui(target, text, keyboard, db=services.db, edit=edit)


@router.message(AdminKeyStates.description)
async def key_add_description(
    message: Message, state: FSMContext, services: Services
) -> None:
    description = (message.text or "").strip()
    if description == "-":
        description = ""
    await state.update_data(description=description[:1000])
    await _key_secret_step(message, state, services)


def _secret_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Продавать вручную (без секрета)",
                    callback_data="admin:key:skipsecret",
                )
            ],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="admin:keys")],
        ]
    )


async def _key_secret_step(
    target: Message | CallbackQuery,
    state: FSMContext,
    services: Services,
    *,
    edit: bool = False,
) -> None:
    await state.set_state(AdminKeyStates.secret)
    await ui.reply_ui(
        target,
        "Шаг 5/5. Секрет ключа — то, что покупатель получит автоматически "
        "после оплаты (например, сам API-ключ).\n\n"
        "Если секрета нет — продажа пойдёт вручную.",
        _secret_keyboard(),
        db=services.db,
        edit=edit,
    )


@router.message(AdminKeyStates.secret)
async def key_add_secret(
    message: Message, state: FSMContext, services: Services
) -> None:
    secret = (message.text or "").strip()
    if secret == "-":
        secret = ""
    await state.update_data(secret=secret[:2000])
    await _key_confirm(message, state, services)


@router.callback_query(F.data == "admin:key:skipsecret")
async def key_skip_secret(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    await state.update_data(secret="")
    await _key_confirm(callback, state, services, edit=True)
    await callback.answer()


@router.callback_query(F.data == "admin:key:skipdesc")
async def key_skip_description(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    await state.update_data(description="")
    await _key_secret_step(callback, state, services, edit=True)
    await callback.answer()


@router.callback_query(F.data == "admin:key:save")
async def key_save(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    data = await state.get_data()
    title = str(data.get("title") or "").strip()
    price = str(data.get("price") or "").strip()
    currency = str(data.get("currency") or "USD").upper()
    if not title or not price:
        await state.clear()
        await callback.answer("Данные потеряны, начни заново", show_alert=True)
        await _show_keys(callback, services, edit=True)
        return
    offer_id = await repo.add_key_offer(
        services.db,
        title=title,
        description=str(data.get("description") or ""),
        price=price,
        currency=currency,
        payments=getattr(services.config, "key_offer_payments", ""),
        secret=str(data.get("secret") or ""),
    )
    await state.clear()
    offer = await repo.get_key_offer(services.db, offer_id)
    if offer is None:
        await callback.answer("Ошибка сохранения", show_alert=True)
        await _show_keys(callback, services, edit=True)
        return
    await ui.reply_ui(
        callback,
        _key_card_text(offer),
        _key_card_keyboard(offer),
        db=services.db,
        edit=True,
    )
    await callback.answer("Ключ добавлен")


@router.callback_query(F.data.startswith("admin:key:edit:"))
async def key_edit_start(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    parts = callback.data.split(":")
    if len(parts) != 5:
        await callback.answer("Некорректные данные", show_alert=True)
        return
    field = parts[3]
    try:
        offer_id = int(parts[4])
    except ValueError:
        await callback.answer("Некорректный ключ", show_alert=True)
        return
    offer = await repo.get_key_offer(services.db, offer_id)
    if offer is None:
        await callback.answer("Ключ не найден", show_alert=True)
        return
    await state.set_state(AdminKeyStates.edit)
    await state.update_data(offer_id=offer_id, field=field)
    prompts = {
        "title": "Новое название:",
        "price": "Новая цена числом:",
        "desc": "Новое описание (символ <code>-</code> — очистить):",
        "secret": "Новый секрет для автовыдачи (символ <code>-</code> — очистить):",
        "title_en": "Название на английском — его видят EN-пользователи "
        "(символ <code>-</code> — очистить):",
        "desc_en": "Описание на английском (символ <code>-</code> — очистить):",
    }
    await ui.reply_ui(
        callback,
        prompts.get(field, "Новое значение:"),
        _fsm_cancel(f"admin:key:view:{offer_id}"),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.message(AdminKeyStates.edit)
async def key_edit_value(
    message: Message, state: FSMContext, services: Services
) -> None:
    data = await state.get_data()
    try:
        offer_id = int(data["offer_id"])
    except (KeyError, TypeError, ValueError):
        await state.clear()
        await ui.reply_ui(message, "❌ Ключ не найден.", db=services.db)
        return
    offer = await repo.get_key_offer(services.db, offer_id)
    if offer is None:
        await state.clear()
        await ui.reply_ui(message, "❌ Ключ не найден.", db=services.db)
        return
    value = (message.text or "").strip()
    field = data.get("field")
    title = str(offer["title"])
    description = str(offer["description"] or "")
    price = str(offer["price"])
    currency = str(offer["currency"] or "USD")
    secret = str(offer["secret"] or "")
    title_en = str(offer["title_en"] or "")
    description_en = str(offer["description_en"] or "")
    if field == "secret":
        secret = "" if value == "-" else value[:2000]
    elif field == "title_en":
        title_en = "" if value == "-" else value[:120]
    elif field == "desc_en":
        description_en = "" if value == "-" else value[:1000]
    elif field == "title":
        if len(value) < 2:
            await ui.reply_ui(
                message,
                "❌ Название слишком короткое. Напиши ещё раз:",
                _fsm_cancel(f"admin:key:view:{offer_id}"),
                db=services.db,
            )
            return
        title = value[:120]
    elif field == "price":
        raw = value.replace(",", ".")
        try:
            valid = float(raw) > 0
        except ValueError:
            valid = False
        if not valid:
            await ui.reply_ui(
                message,
                "❌ Цена должна быть положительным числом. Напиши ещё раз:",
                _fsm_cancel(f"admin:key:view:{offer_id}"),
                db=services.db,
            )
            return
        price = raw
    elif field == "desc":
        description = "" if value == "-" else value[:1000]
    else:
        await state.clear()
        await ui.reply_ui(message, "❌ Неизвестное поле.", db=services.db)
        return
    await repo.update_key_offer(
        services.db,
        offer_id,
        title=title,
        description=description,
        price=price,
        currency=currency,
        payments=offer["payments"] or None,
        secret=secret,
        title_en=title_en,
        description_en=description_en,
    )
    await state.clear()
    updated = await repo.get_key_offer(services.db, offer_id)
    await ui.reply_ui(
        message,
        _key_card_text(updated),
        _key_card_keyboard(updated),
        db=services.db,
    )


async def _manual_tribute_minor(services: Services) -> int:
    raw = await repo.get_setting(services.db, "revenue_tribute_minor")
    if raw is not None:
        try:
            return max(0, int(raw))
        except (TypeError, ValueError):
            return 0
    config = getattr(services, "config", None)
    raw = getattr(config, "revenue_tribute_rub", "")
    try:
        return max(0, parse_price_to_minor(str(raw)))
    except (ValueError, ArithmeticError):
        return 0


async def _display_members(services: Services, fallback: int) -> int:
    raw = await repo.get_setting(services.db, "revenue_members")
    if raw is None:
        config = getattr(services, "config", None)
        raw = getattr(config, "revenue_members", "")
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return fallback


async def stats_text(services: Services) -> str:
    data = await repo.stats(services.db)
    rev = await repo.revenue_report(services.db)
    config = getattr(services, "config", None)
    crypto_rub = _crypto_rub_minor(
        rev.get("crypto_by_coin"),
        getattr(config, "cryptopay_rub_per_usdt", None),
    )
    tribute = await _manual_tribute_minor(services)
    total_rub = int(rev["rub_minor"]) + crypto_rub + tribute
    members_shown = await _display_members(services, int(data["members"]))
    pe_enabled, pe_pack = await ui.get_ui_prefs(services.db)
    private_paid = int(rev["count"])
    key_paid = max(0, int(data["paid_orders"]) - private_paid)

    lines = [
        "👑 <b>Админ-панель и статистика</b>",
        "",
        f"👤 Пользователей: <b>{data['users']}</b>",
        f"💬 В приватке: <b>{members_shown}</b>",
        f"🔓 Активных доступов: <b>{data['active']}</b>",
        f"🔄 Автопродление ВКЛ: <b>{data['auto_renew_orders']}</b> · ⛔ Отменено: <b>{data['canceled_orders']}</b>",
        f"✅ Оплаченных заказов: <b>{data['paid_orders']}</b> "
        f"(приватка {private_paid} · ключи {key_paid}) · "
        f"ожидают: {data['pending_orders']}",
        f"🪙 Крипто-переводов: <b>{rev['crypto_count']}</b>",
        f"💰 Выручка с приватки: <b>{format_rub(total_rub)}</b>",
        f"   бот {format_rub(int(rev['rub_minor']))} · "
        f"крипта ≈{format_rub(crypto_rub)} · Tribute {format_rub(tribute)}",
        f"💰 Платежей проведено: <b>{data['payments_total']}</b> · 🔁 Возвратов: <b>{data['refunds_total']}</b>",
        f"💎 Прем-эмодзи: <b>{'ВКЛ' if pe_enabled else 'ВЫКЛ'}</b> (пак #{pe_pack})",
    ]

    by_provider = data.get("by_provider") or []
    lines.append("\n📊 <b>Платежи по провайдерам (приватка)</b>")
    if by_provider:
        for row in by_provider:
            title = services.payments.provider_title(str(row["provider"]))
            lines.append(
                f"• <b>{title}</b> ({row['currency']}): "
                f"{int(row['count'])} шт. на <b>{float(row['total_amount']):.2f} {row['currency']}</b>"
            )
    else:
        lines.append("• Пока нет проведённых платежей")

    keys_by_provider = data.get("keys_by_provider") or []
    if keys_by_provider:
        lines.append("\n🔑 <b>Ключи</b>")
        for row in keys_by_provider:
            title = services.payments.provider_title(str(row["provider"]))
            lines.append(
                f"• <b>{title}</b> ({row['currency']}): "
                f"{int(row['count'])} шт. на <b>{float(row['total_amount']):.2f} {row['currency']}</b>"
            )

    refunds_by_provider = data.get("refunds_by_provider") or []
    if refunds_by_provider:
        lines.append("\n🔁 <b>Возвраты по провайдерам</b>")
        for row in refunds_by_provider:
            title = services.payments.provider_title(str(row["provider"]))
            lines.append(
                f"• <b>{title}</b> ({row['currency']}): "
                f"{int(row['count'])} шт. на {float(row['total_amount']):.2f} {row['currency']} "
                f"(-{int(row['days_revoked'])} дн.)"
            )

    return "\n".join(lines)


def _revenue_since(period: str) -> int | None:
    """Moscow-day boundaries so the report matches the owner's clock."""
    if period == "all":
        return None
    now = datetime.now(UTC).astimezone(ZoneInfo("Europe/Moscow"))
    if period == "today":
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        days = 7 if period == "7d" else 30
        start = (now - timedelta(days=days - 1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
    return int(start.timestamp())


def _native_amount(value: object, currency: object) -> str:
    code = str(currency or "").upper()
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    if code == "XTR":
        return f"{int(round(number))} ⭐"
    if abs(number - round(number)) < 1e-9:
        return f"{int(round(number))} {code}"
    return f"{number:.2f} {code}"


def revenue_keyboard(period: str = "all") -> InlineKeyboardMarkup:
    options = [
        ("Сегодня", "today"),
        ("7 дней", "7d"),
        ("30 дней", "30d"),
        ("Всё время", "all"),
    ]
    rows = []
    for idx in range(0, len(options), 2):
        rows.append(
            [
                InlineKeyboardButton(
                    text=title,
                    callback_data=f"admin:revenue:{key}",
                    style="success" if key == period else "primary",
                )
                for title, key in options[idx : idx + 2]
            ]
        )
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:stats")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _crypto_rub_minor(rows: object, rate: object) -> int:
    """Approximate RUB value of USDT crypto transfers at the configured rate."""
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


async def revenue_text(services: Services, period: str = "all") -> str:
    labels = {
        "today": "сегодня",
        "7d": "последние 7 дней",
        "30d": "последние 30 дней",
        "all": "за всё время",
    }
    data = await repo.revenue_report(services.db, _revenue_since(period))
    rate = getattr(services.config, "cryptopay_rub_per_usdt", None)
    orders_rub = int(data["rub_minor"])
    crypto_rub = _crypto_rub_minor(data.get("crypto_by_coin"), rate)
    crypto_count = int(data.get("crypto_count") or 0)
    crypto_buyers = int(data.get("crypto_buyers") or 0)
    total_rub = orders_rub + crypto_rub

    lines = [
        "💰 <b>Доходы с приватки</b>",
        f"Период: <b>{labels.get(period, labels['all'])}</b>",
        "",
        f"💵 Всего: <b>{format_money(total_rub, 'rub')}</b>",
    ]
    if crypto_count:
        lines.append(f"   • подписки в боте: {format_money(orders_rub, 'rub')}")
        lines.append(
            f"   • крипто-переводы: ≈{format_money(crypto_rub, 'rub')}"
        )
    lines.extend(
        [
            f"✅ Оплат: <b>{data['count']}</b> · "
            f"👥 Покупателей: <b>{data['buyers']}</b>",
        ]
    )
    if crypto_count:
        lines.append(
            f"🪙 Крипто-переводов: <b>{crypto_count}</b> · "
            f"👥 Покупателей: <b>{crypto_buyers}</b>"
        )
    if period != "all":
        all_rub = int(data["all_time_rub_minor"]) + _crypto_rub_minor(
            data.get("crypto_all_by_coin"), rate
        )
        lines.append(
            f"📈 За всё время: <b>{format_money(all_rub, 'rub')}</b>"
            f" · {data['all_time_count']} оплат"
        )
    lines.append("\n📊 <b>По платёжкам</b>")
    providers = data.get("by_provider") or []
    if providers:
        for row in providers:
            title = services.payments.provider_title(str(row["provider"]))
            native = _native_amount(row["charge_total"], row["charge_currency"])
            suffix = f" · {native}" if native and str(row["charge_currency"]) != "RUB" else ""
            lines.append(
                f"• <b>{title}</b> — "
                f"{format_money(int(row['rub_minor']), 'rub')} · "
                f"{int(row['count'])} шт.{suffix}"
            )
    else:
        lines.append("• Пока нет оплаченных подписок")

    crypto_rows = data.get("crypto_by_coin") or []
    if crypto_rows:
        lines.append("\n🪙 <b>Крипто-переводы (Bitget)</b>")
        for row in crypto_rows:
            coin = str(row["coin"]).upper()
            native = _native_amount(row["total"], coin)
            approx = ""
            if coin == "USDT" and rate:
                approx = f" · ≈{format_money(int(round(float(row['total']) * float(rate) * 100)), 'rub')}"
            lines.append(
                f"• <b>{coin}</b> — {native} · {int(row['count'])} шт.{approx}"
            )
        if any(str(row["coin"]).upper() != "USDT" for row in crypto_rows):
            lines.append("   (не-USDT переводы в рублях не пересчитаны)")

    refunds = data.get("refunds") or []
    if refunds:
        lines.append("\n🔁 <b>Возвраты</b>")
        for row in refunds:
            title = services.payments.provider_title(str(row["provider"]))
            native = _native_amount(row["total"], row["currency"])
            lines.append(
                f"• <b>{title}</b> — {native or '—'} · {int(row['count'])} шт."
            )

    if (
        getattr(services.config, "tribute_subscription_url", "")
        and getattr(services, "tribute", None) is None
    ):
        lines.append(
            "\n⚠️ Оплаты через Tribute-ссылку сюда не попадают: "
            "у неё нет вебхука в боте. Их видно только в кабинете Tribute."
        )
    return "\n".join(lines)


def _providers_text(services: Services) -> str:
    lines = ["💳 <b>Способы оплаты</b>\n"]
    if services.tribute is not None:
        lines.append(
            f"✅ <b>Tribute API</b>\n   webhook: <code>{services.config.tribute_webhook_url}</code>"
        )
    else:
        lines.append("⛔ <b>Tribute API</b> — нет TRIBUTE_API_KEY")
    if services.config.tribute_subscription_url:
        lines.append(
            "✅ <b>Tribute по ссылке</b> (доступ выдаёт Tribute)\n"
            f"   <code>{services.config.tribute_subscription_url}</code>"
        )
    if services.cryptobot is not None:
        rate = services.config.cryptopay_rub_per_usdt
        lines.append(
            "✅ <b>CryptoBot</b> "
            f"({services.config.cryptopay_asset}"
            + (f", {rate:g} RUB/USDT" if rate else "")
            + ")\n"
            f"   webhook: <code>{services.config.cryptobot_webhook_url}</code>"
        )
    else:
        lines.append("⛔ <b>CryptoBot</b> — нет CRYPTOPAY_TOKEN")
    if services.lolz is not None:
        lines.append(
            f"✅ <b>Lolz</b>\n   webhook: <code>{services.config.lolz_webhook_url}</code>"
        )
    else:
        lines.append(
            "⛔ <b>Lolz</b> — нет LOLZ_TOKEN / LOLZ_MERCHANT_ID / LOLZ_MERCHANT_SECRET"
        )
    if services.xrocket is not None:
        lines.append(
            f"✅ <b>xRocket</b>\n   webhook: <code>{services.config.xrocket_webhook_url}</code>"
        )
    else:
        lines.append("⛔ <b>xRocket</b> — нет XROCKET_TOKEN / XROCKET_WEBHOOK_SECRET")
    return "\n".join(lines)


@router.message(Command("admin"))
async def admin_panel(message: Message, services: Services) -> None:
    await ui.reply_ui(
        message,
        await stats_text(services),
        await admin_menu(services),
        db=services.db,
    )


@router.message(Command("stats"))
async def stats(message: Message, services: Services) -> None:
    await ui.reply_ui(
        message,
        await stats_text(services),
        await admin_menu(services),
        db=services.db,
    )


@router.callback_query(F.data == "admin:stats")
async def stats_callback(callback: CallbackQuery, services: Services) -> None:
    await ui.reply_ui(
        callback,
        await stats_text(services),
        await admin_menu(services),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.message(Command("revenue"))
async def revenue_command(message: Message, services: Services) -> None:
    await ui.reply_ui(
        message,
        await revenue_text(services, "all"),
        revenue_keyboard("all"),
        db=services.db,
    )


@router.callback_query(F.data == "admin:revenue")
async def revenue_callback(callback: CallbackQuery, services: Services) -> None:
    await ui.reply_ui(
        callback,
        await revenue_text(services, "all"),
        revenue_keyboard("all"),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:revenue:"))
async def revenue_period_callback(
    callback: CallbackQuery, services: Services
) -> None:
    period = (callback.data or "").rsplit(":", 1)[-1]
    if period not in {"today", "7d", "30d", "all"}:
        period = "all"
    await ui.reply_ui(
        callback,
        await revenue_text(services, period),
        revenue_keyboard(period),
        db=services.db,
        edit=True,
    )
    await callback.answer()


async def _kick_expired_text(services: Services) -> tuple[str, InlineKeyboardMarkup]:
    rows = await repo.list_members_without_access(services.db)
    lines = ["🧹 <b>Участники без активного доступа</b>", ""]
    if not rows:
        lines.append("✅ Все известные участники с активным доступом.")
        return "\n".join(lines), InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:stats")]
            ]
        )
    lines.append(f"Найдено: <b>{len(rows)}</b>\n")
    for row in rows[:30]:
        username = str(row["username"] or "")
        name = f"@{html.escape(username)}" if username else html.escape(
            str(row["first_name"] or "—")
        )
        last_text = (
            f"до {format_until(int(row['last_end']))}"
            if row["last_end"]
            else "нет записи"
        )
        lines.append(
            f"• {name} · <code>{int(row['user_id'])}</code> · "
            f"{html.escape(str(row['origin']))} · {last_text}"
        )
    if len(rows) > 30:
        lines.append(f"… и ещё {len(rows) - 30}")
    lines.append(
        "\n⚠️ Сюда попадают и участники, оплатившие Tribute вне бота. "
        "Администраторы канала пропускаются автоматически. "
        "Проверь список перед подтверждением."
    )
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"🧹 Кикнуть {len(rows)}",
                    callback_data="admin:kick_expired:confirm",
                    style="danger",
                )
            ],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:stats")],
        ]
    )
    return "\n".join(lines), keyboard


@router.message(Command("kick_expired"))
async def kick_expired_command(message: Message, services: Services) -> None:
    text, keyboard = await _kick_expired_text(services)
    await ui.reply_ui(message, text, keyboard, db=services.db)


@router.callback_query(F.data == "admin:kick_expired")
async def kick_expired_preview(callback: CallbackQuery, services: Services) -> None:
    text, keyboard = await _kick_expired_text(services)
    await ui.reply_ui(callback, text, keyboard, db=services.db, edit=True)
    await callback.answer()


@router.callback_query(F.data == "admin:kick_expired:confirm")
async def kick_expired_confirm(callback: CallbackQuery, services: Services) -> None:
    rows = await repo.list_members_without_access(services.db)
    kicked = 0
    failed = 0
    for row in rows:
        try:
            ok = await services.access.kick(
                int(row["user_id"]), reason="expired or no tracked access"
            )
            kicked += int(bool(ok))
            failed += int(not ok)
        except Exception:  # noqa: BLE001 - one member must not stop the cleanup
            failed += 1
            log.exception("kick_expired failed for %s", row["user_id"])
        await asyncio.sleep(0.1)
    await ui.reply_ui(
        callback,
        f"🧹 Готово.\n\nКикнуто: <b>{kicked}</b>\n"
        f"Не удалось/уже вышли: <b>{failed}</b>",
        InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:stats")]
            ]
        ),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.message(Command("tribute"))
async def set_tribute_amount(message: Message, services: Services) -> None:
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await ui.reply_ui(
            message,
            "Формат: <code>/tribute 4365</code> — сколько заработано через Tribute.",
            db=services.db,
        )
        return
    try:
        amount = parse_price_to_minor(parts[1].strip())
    except (ValueError, ArithmeticError):
        await ui.reply_ui(message, "❌ Сумма должна быть числом.", db=services.db)
        return
    await repo.set_setting(
        services.db, "revenue_tribute_minor", str(amount)
    )
    revenue = getattr(services, "revenue", None)
    if revenue is not None:
        await revenue.post()
    await ui.reply_ui(
        message,
        f"✅ Tribute: <b>{format_money(amount, 'rub')}</b>. Пост обновлён.",
        db=services.db,
    )


@router.message(Command("members"))
async def set_revenue_members(message: Message, services: Services) -> None:
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await ui.reply_ui(
            message,
            "Формат: <code>/members 31</code> — сколько человек в приватке.",
            db=services.db,
        )
        return
    try:
        count = int(parts[1].strip())
    except ValueError:
        await ui.reply_ui(message, "❌ Нужно целое число.", db=services.db)
        return
    if not 0 <= count <= 1_000_000:
        await ui.reply_ui(message, "❌ Слишком большое число.", db=services.db)
        return
    await repo.set_setting(services.db, "revenue_members", str(count))
    revenue = getattr(services, "revenue", None)
    if revenue is not None:
        await revenue.post()
    await ui.reply_ui(
        message,
        f"✅ В приватке: <b>{count}</b> человек. Пост обновлён.",
        db=services.db,
    )


@router.message(Command("revenue_post"))
async def revenue_post_now(message: Message, services: Services) -> None:
    revenue = getattr(services, "revenue", None)
    if revenue is None:
        await ui.reply_ui(message, "❌ Сервис отчёта не подключён.", db=services.db)
        return
    message_id = await revenue.post()
    await ui.reply_ui(
        message,
        f"✅ Пост обновлён: message_id=<code>{message_id}</code>",
        db=services.db,
    )


@router.callback_query(F.data == "admin:providers")
async def providers_callback(callback: CallbackQuery, services: Services) -> None:
    await ui.reply_ui(
        callback,
        _providers_text(services),
        await admin_menu(services),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.callback_query(F.data == "admin:pe:toggle")
async def toggle_premium_emoji(callback: CallbackQuery, services: Services) -> None:
    enabled, _ = await ui.get_ui_prefs(services.db)
    await ui.set_ui_enabled(services.db, not enabled)
    await ui.reply_ui(
        callback,
        await stats_text(services),
        await admin_menu(services),
        db=services.db,
        edit=True,
    )
    await callback.answer(
        f"Прем-эмодзи: {'ВКЛ' if not enabled else 'ВЫКЛ'}"
    )


@router.callback_query(F.data.startswith("admin:pack:"))
async def switch_premium_pack(callback: CallbackQuery, services: Services) -> None:
    pack = callback.data.split(":", 2)[2]
    if pack in {"1", "2"}:
        await ui.set_ui_pack(services.db, pack)
    await ui.reply_ui(
        callback,
        await stats_text(services),
        await admin_menu(services),
        db=services.db,
        edit=True,
    )
    await callback.answer(f"Выбран пак #{pack}")


@router.message(Command("premiumemoji"))
async def cmd_premium_emoji(message: Message, services: Services) -> None:
    parts = (message.text or "").split()
    enabled, _ = await ui.get_ui_prefs(services.db)
    target = (
        parts[1].lower() in {"on", "1", "true", "yes"}
        if len(parts) > 1
        else not enabled
    )
    await ui.set_ui_enabled(services.db, target)
    await ui.reply_ui(
        message,
        f"💎 Премиум-эмодзи: <b>{'ВКЛ' if target else 'ВЫКЛ'}</b>",
        await admin_menu(services),
        db=services.db,
    )


@router.message(Command("premiumpack"))
async def cmd_premium_pack(message: Message, services: Services) -> None:
    parts = (message.text or "").split()
    if len(parts) != 2 or parts[1] not in {"1", "2"}:
        await ui.reply_ui(
            message,
            "Формат: <code>/premiumpack 1</code> или <code>/premiumpack 2</code>",
            db=services.db,
        )
        return
    await ui.set_ui_pack(services.db, parts[1])
    await ui.reply_ui(
        message,
        f"🎁 Выбран пак премиум-эмодзи <b>#{parts[1]}</b>",
        await admin_menu(services),
        db=services.db,
    )


@router.message(Command("editmode"))
async def cmd_edit_mode(message: Message, services: Services) -> None:
    parts = (message.text or "").split()
    current = await ui.get_edit_pref(services.db)
    if len(parts) > 1:
        arg = parts[1].lower()
        if arg in {"on", "1", "true", "yes", "вкл"}:
            current = True
        elif arg in {"off", "0", "false", "no", "выкл"}:
            current = False
        else:
            await ui.reply_ui(
                message,
                "❌ Формат: <code>/editmode on</code> — редактировать сообщения, "
                "<code>/editmode off</code> — отправлять новые.",
                db=services.db,
            )
            return
        await ui.set_edit_pref(services.db, current)
    mode = (
        "✏️ редактирование текущих сообщений"
        if current
        else "📨 отправка новых сообщений"
    )
    await ui.reply_ui(
        message,
        f"🔧 Режим ответов бота: <b>{mode}</b>\n\n"
        "<code>/editmode</code> — показать текущий режим,\n"
        "<code>/editmode on</code> — по кнопкам редактировать текущее сообщение,\n"
        "<code>/editmode off</code> — отправлять новое сообщение (по умолчанию).",
        await admin_menu(services),
        db=services.db,
    )


@router.callback_query(F.data == "admin:sync")
async def sync_callback(callback: CallbackQuery, services: Services) -> None:
    asyncio.create_task(services.access.reconcile())
    asyncio.create_task(services.payments.reconcile_pending_orders())
    await callback.answer("Синхронизация запущена", show_alert=True)


@router.message(Command("sync"))
async def sync(message: Message, services: Services) -> None:
    asyncio.create_task(services.access.reconcile())
    asyncio.create_task(services.payments.reconcile_pending_orders())
    await ui.reply_ui(
        message,
        "🔄 Синхронизация участников и pending-платежей запущена в фоне.",
        db=services.db,
    )


async def _plans_text(services: Services) -> str:
    rows = await repo.list_plans(services.db, active_only=False)
    rows = [row for row in rows if not str(row["code"]).startswith("key_")]
    if not rows:
        return "📋 Тарифов нет. Нажми «➕ Добавить тариф» — мастер всё спросит."
    lines = ["📋 <b>Тарифы</b>\n"]
    for row in rows:
        state = "✅" if row["active"] else "⛔"
        stars = f" · {int(row['stars_amount'])} ⭐️" if row["stars_amount"] else ""
        lines.append(
            f"{state} <code>{row['code']}</code> · {row['title']} · "
            f"{int(row['days'])} дн. · {row['period']} · "
            f"{format_money(int(row['price']), str(row['currency']))}{stars}"
        )
    return "\n".join(lines)


@router.message(Command("plans"))
async def plans(message: Message, services: Services) -> None:
    await ui.reply_ui(
        message,
        await _plans_text(services),
        await _plans_keyboard(services),
        db=services.db,
    )


async def _plans_keyboard(services: Services) -> InlineKeyboardMarkup:
    plans = await repo.list_plans(services.db)
    plans = [plan for plan in plans if not str(plan["code"]).startswith("key_")]
    rows = [
        [
            InlineKeyboardButton(
                text=f"🗑 {plan['code']}",
                callback_data=f"admin:plan:del:{plan['code']}",
                style="danger",
            )
        ]
        for plan in plans
    ]
    rows.append(
        [
            InlineKeyboardButton(
                text="➕ Добавить тариф",
                callback_data="admin:plan:add",
                style="success",
            )
        ]
    )
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:stats")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == "admin:plans")
async def plans_callback(callback: CallbackQuery, services: Services) -> None:
    await ui.reply_ui(
        callback,
        await _plans_text(services),
        await _plans_keyboard(services),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:plan:del:"))
async def plan_deactivate_callback(
    callback: CallbackQuery, services: Services
) -> None:
    code = callback.data.split(":", 3)[3]
    ok = await repo.deactivate_plan(services.db, code)
    await callback.answer("Тариф отключён" if ok else "Тариф не найден")
    await ui.reply_ui(
        callback,
        await _plans_text(services),
        await _plans_keyboard(services),
        db=services.db,
        edit=True,
    )


PLAN_PERIOD_LABELS = {
    "onetime": "Разовый",
    "weekly": "Неделя",
    "monthly": "Месяц",
    "quarterly": "3 месяца",
    "halfyearly": "6 месяцев",
    "yearly": "Год",
}


def _plan_cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="⬅️ Отмена",
                    callback_data="admin:plan:add:cancel",
                )
            ]
        ]
    )


def _plan_currency_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="₽ Рубли", callback_data="admin:plan:cur:rub", style="primary"
                ),
                InlineKeyboardButton(
                    text="$ Доллары", callback_data="admin:plan:cur:usd", style="primary"
                ),
            ],
            [
                InlineKeyboardButton(
                    text="⬅️ Отмена", callback_data="admin:plan:add:cancel"
                )
            ],
        ]
    )


def _plan_period_keyboard() -> InlineKeyboardMarkup:
    items = list(PLAN_PERIOD_LABELS.items())
    rows = []
    for idx in range(0, len(items), 2):
        rows.append(
            [
                InlineKeyboardButton(
                    text=label, callback_data=f"admin:plan:period:{period}"
                )
                for period, label in items[idx : idx + 2]
            ]
        )
    rows.append(
        [InlineKeyboardButton(text="⬅️ Отмена", callback_data="admin:plan:add:cancel")]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == "admin:plan:add")
async def plan_add_start(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    await state.clear()
    await state.set_state(AdminPlanStates.code)
    await ui.reply_ui(
        callback,
        "➕ <b>Новый тариф</b>\n\n"
        "Шаг 1 из 6: отправь короткий код тарифа, например <code>monthly</code>.\n"
        "Если такой код уже есть — тариф обновится.",
        _plan_cancel_keyboard(),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.message(AdminPlanStates.code, F.text)
async def plan_add_code(
    message: Message, state: FSMContext, services: Services
) -> None:
    code = (message.text or "").strip().lower()
    valid = (
        2 <= len(code) <= 32
        and code.replace("_", "").replace("-", "").isalnum()
    )
    if not valid:
        await ui.reply_ui(
            message,
            "❌ Код должен быть 2–32 символа: буквы, цифры, <code>_</code> или <code>-</code>.",
            _plan_cancel_keyboard(),
            db=services.db,
        )
        return
    await state.update_data(code=code)
    await state.set_state(AdminPlanStates.title)
    await ui.reply_ui(
        message,
        "Шаг 2 из 6: как тариф называется для покупателей?\n"
        "Например: <code>1 месяц</code>",
        _plan_cancel_keyboard(),
        db=services.db,
    )


@router.message(AdminPlanStates.title, F.text)
async def plan_add_title(
    message: Message, state: FSMContext, services: Services
) -> None:
    title = (message.text or "").strip()
    if not 1 <= len(title) <= 64:
        await ui.reply_ui(
            message,
            "❌ Название должно быть от 1 до 64 символов.",
            _plan_cancel_keyboard(),
            db=services.db,
        )
        return
    await state.update_data(title=title)
    await state.set_state(AdminPlanStates.title_en)
    await ui.reply_ui(
        message,
        "Шаг 3 из 6: название на английском — его увидят EN-пользователи.\n"
        "Например: <code>1 month</code>. Можно пропустить.",
        _plan_skip_en_keyboard(),
        db=services.db,
    )


def _plan_skip_en_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Пропустить", callback_data="admin:plan:skiptitleen"
                )
            ],
            [
                InlineKeyboardButton(
                    text="⬅️ Отмена", callback_data="admin:plan:add:cancel"
                )
            ],
        ]
    )


@router.message(AdminPlanStates.title_en, F.text)
async def plan_add_title_en(
    message: Message, state: FSMContext, services: Services
) -> None:
    title_en = (message.text or "").strip()
    if title_en == "-":
        title_en = ""
    if len(title_en) > 64:
        await ui.reply_ui(
            message,
            "❌ Слишком длинное название (максимум 64 символа).",
            _plan_skip_en_keyboard(),
            db=services.db,
        )
        return
    await state.update_data(title_en=title_en)
    await state.set_state(AdminPlanStates.days)
    await ui.reply_ui(
        message,
        "Шаг 4 из 6: сколько дней доступа?\nНапример: <code>30</code>",
        _plan_cancel_keyboard(),
        db=services.db,
    )


@router.callback_query(F.data == "admin:plan:skiptitleen")
async def plan_skip_title_en(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    await state.update_data(title_en="")
    await state.set_state(AdminPlanStates.days)
    await ui.reply_ui(
        callback,
        "Шаг 4 из 6: сколько дней доступа?\nНапример: <code>30</code>",
        _plan_cancel_keyboard(),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.message(AdminPlanStates.days, F.text)
async def plan_add_days(
    message: Message, state: FSMContext, services: Services
) -> None:
    try:
        days = int((message.text or "").strip())
    except ValueError:
        days = 0
    if not 1 <= days <= 3650:
        await ui.reply_ui(
            message,
            "❌ Дней должно быть от 1 до 3650.",
            _plan_cancel_keyboard(),
            db=services.db,
        )
        return
    await state.update_data(days=days)
    await state.set_state(None)
    await ui.reply_ui(
        message,
        "Шаг 5 из 6: в какой валюте цена тарифа?",
        _plan_currency_keyboard(),
        db=services.db,
    )


@router.callback_query(F.data.startswith("admin:plan:cur:"))
async def plan_add_currency(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    currency = (callback.data or "").rsplit(":", 1)[-1]
    data = await state.get_data()
    if not data.get("code") or "days" not in data or currency not in {"rub", "usd"}:
        await callback.answer("Сессия истекла, начни заново", show_alert=True)
        return
    await state.update_data(currency=currency)
    await state.set_state(AdminPlanStates.price)
    symbol = "₽" if currency == "rub" else "$"
    await ui.reply_ui(
        callback,
        f"Шаг 6 из 6: цена в {symbol}?\nНапример: <code>399</code> или <code>4.99</code>",
        _plan_cancel_keyboard(),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.message(AdminPlanStates.price, F.text)
async def plan_add_price(
    message: Message, state: FSMContext, services: Services
) -> None:
    try:
        price = parse_price_to_minor((message.text or "").strip())
    except (ValueError, ArithmeticError):
        await ui.reply_ui(
            message,
            "❌ Некорректная цена. Отправь число, например <code>399</code>.",
            _plan_cancel_keyboard(),
            db=services.db,
        )
        return
    await state.update_data(price=price)
    await state.set_state(None)
    await ui.reply_ui(
        message,
        "Какой период у тарифа?",
        _plan_period_keyboard(),
        db=services.db,
    )


@router.callback_query(F.data.startswith("admin:plan:period:"))
async def plan_add_finish(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    period = (callback.data or "").rsplit(":", 1)[-1]
    data = await state.get_data()
    required = {"code", "title", "days", "price", "currency"}
    if not required.issubset(data) or period not in PERIODS:
        await callback.answer("Сессия истекла, начни заново", show_alert=True)
        return
    code = str(data["code"])
    await repo.add_plan(
        services.db,
        code=code,
        title=str(data["title"]),
        title_en=str(data.get("title_en") or ""),
        days=int(data["days"]),
        period=period,
        price=int(data["price"]),
        currency=str(data["currency"]),
    )
    await state.clear()
    await ui.reply_ui(
        callback,
        f"✅ <b>Тариф сохранён</b>\n\n"
        f"<code>{code}</code> · {html.escape(str(data['title']))} · "
        f"{int(data['days'])} дн. · {format_money(int(data['price']), str(data['currency']))}",
        await _plans_keyboard(services),
        db=services.db,
        edit=True,
    )
    await callback.answer("Тариф сохранён")


@router.callback_query(F.data == "admin:plan:add:cancel")
async def plan_add_cancel(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    await state.clear()
    await ui.reply_ui(
        callback,
        await _plans_text(services),
        await _plans_keyboard(services),
        db=services.db,
        edit=True,
    )
    await callback.answer("Отменено")


@router.message(Command("addplan"))
async def add_plan(message: Message, services: Services) -> None:
    parts = (message.text or "").split(maxsplit=5)
    if len(parts) < 6:
        await ui.reply_ui(
            message,
            "Формат: <code>/addplan КОД ДНЕЙ ПЕРИОД ЦЕНА НАЗВАНИЕ</code>\n"
            "Например: <code>/addplan monthly 30 monthly 299 Месяц</code>\n"
            f"Периоды: {', '.join(sorted(PERIODS))}",
            db=services.db,
        )
        return

    _, code, days_raw, period, price_raw, title = parts
    try:
        days = int(days_raw)
        price = parse_price_to_minor(price_raw)
    except ValueError as exc:
        await ui.reply_ui(message, f"❌ Ошибка: {exc}", db=services.db)
        return
    if period not in PERIODS:
        await ui.reply_ui(
            message,
            f"❌ Период должен быть одним из: {', '.join(sorted(PERIODS))}",
            db=services.db,
        )
        return
    if days <= 0:
        await ui.reply_ui(message, "❌ Дней должно быть больше нуля.", db=services.db)
        return

    await repo.add_plan(
        services.db,
        code=code,
        title=title,
        days=days,
        period=period,
        price=price,
        currency=services.config.currency,
    )
    await ui.reply_ui(
        message,
        f"✅ Тариф <code>{code}</code> сохранён: "
        f"{format_money(price, services.config.currency)} / {days} дн.",
        db=services.db,
    )


@router.message(Command("delplan"))
async def del_plan(message: Message, services: Services) -> None:
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await ui.reply_ui(message, "Формат: <code>/delplan КОД</code>", db=services.db)
        return
    ok = await repo.deactivate_plan(services.db, parts[1].strip())
    await ui.reply_ui(
        message,
        "✅ Тариф отключён." if ok else "❌ Такой тариф не найден.",
        db=services.db,
    )


@router.message(Command("stars"))
async def set_stars(message: Message, services: Services) -> None:
    parts = (message.text or "").split()
    if len(parts) != 3:
        await ui.reply_ui(
            message,
            "Формат: <code>/stars КОД КОЛИЧЕСТВО</code>\n"
            "Например: <code>/stars monthly 150</code>\n"
            "0 — выключить оплату Stars для тарифа.",
            db=services.db,
        )
        return
    code = parts[1].strip()
    try:
        amount = int(parts[2])
    except ValueError:
        await ui.reply_ui(
            message, "❌ Количество Stars должно быть числом.", db=services.db
        )
        return
    if amount < 0 or amount > 10_000:
        await ui.reply_ui(message, "❌ Stars: от 0 до 10 000.", db=services.db)
        return
    plan = await repo.get_plan_by_code(services.db, code)
    if plan is None:
        await ui.reply_ui(message, "❌ Такой тариф не найден.", db=services.db)
        return
    if amount and plan["period"] not in {"onetime", "monthly"}:
        await ui.reply_ui(
            message,
            "❌ Tribute поддерживает Stars только для периодов <code>onetime</code> "
            "и <code>monthly</code>.",
            db=services.db,
        )
        return
    await repo.set_plan_stars(services.db, code, amount)
    await ui.reply_ui(
        message,
        f"✅ Тариф <code>{code}</code>: Stars "
        + (f"{amount} ⭐️" if amount else "выключены"),
        db=services.db,
    )


@router.message(Command("grant"))
async def grant(message: Message, services: Services) -> None:
    parts = (message.text or "").split()
    if len(parts) != 3:
        await ui.reply_ui(
            message, "Формат: <code>/grant USER_ID ДНЕЙ</code>", db=services.db
        )
        return
    try:
        user_id = int(parts[1])
        days = int(parts[2])
    except ValueError:
        await ui.reply_ui(
            message, "❌ USER_ID и ДНЕЙ должны быть числами.", db=services.db
        )
        return
    if user_id <= 0 or days <= 0:
        await ui.reply_ui(
            message, "❌ USER_ID и ДНЕЙ должны быть положительными.", db=services.db
        )
        return

    ends_at = await services.access.grant_manual(user_id, days, message.from_user.id)
    await ui.reply_ui(
        message,
        f"✅ Доступ выдан <code>{user_id}</code> до {format_until(ends_at)}.",
        db=services.db,
    )


@router.message(Command("revoke"))
async def revoke(message: Message, services: Services) -> None:
    parts = (message.text or "").split()
    if len(parts) != 2:
        await ui.reply_ui(
            message, "Формат: <code>/revoke USER_ID</code>", db=services.db
        )
        return
    try:
        user_id = int(parts[1])
    except ValueError:
        await ui.reply_ui(message, "❌ USER_ID должен быть числом.", db=services.db)
        return
    await services.access.revoke_user(user_id)
    await ui.reply_ui(
        message, f"⛔ Доступы <code>{user_id}</code> отозваны.", db=services.db
    )


@router.message(Command("check"))
async def check(message: Message, services: Services) -> None:
    parts = (message.text or "").split()
    if len(parts) != 2:
        await ui.reply_ui(
            message, "Формат: <code>/check USER_ID</code>", db=services.db
        )
        return
    try:
        user_id = int(parts[1])
    except ValueError:
        await ui.reply_ui(message, "❌ USER_ID должен быть числом.", db=services.db)
        return

    access_until = await repo.access_until(services.db, user_id)
    member = await repo.get_member(services.db, user_id)
    status, is_member = await services.access.member_state(user_id)
    entitlements = await repo.entitlements_for_user(services.db, user_id)
    orders = await repo.orders_for_user(services.db, user_id)

    lines = [
        f"🔎 <b>Проверка {user_id}</b>",
        f"📅 Доступ: {'до ' + format_until(access_until) if access_until else 'нет'}",
        f"💬 В канале: {status} (is_member={is_member})",
        f"🔗 Origin: {member['origin'] if member else '—'}",
    ]
    if entitlements:
        lines.append("\n📄 <b>Entitlements</b>")
        for row in entitlements[:10]:
            lines.append(
                f"#{row['id']} {row['source']} {row['status']} "
                f"до {format_until(int(row['ends_at']))} "
                f"(order={row['order_id'] or '—'})"
            )
    if orders:
        lines.append("\n💳 <b>Заказы</b>")
        for row in orders:
            renew = "🔄" if row["auto_renew"] else "⛔"
            lines.append(
                f"#{row['id']} {row['status']} {renew} "
                f"{format_money(int(row['amount']), str(row['currency']))} "
                f"{row['uuid'] or row['external_id'] or '—'}"
            )
    await ui.reply_ui(message, "\n".join(lines), db=services.db)


@router.message(Command("providers"))
async def providers(message: Message, services: Services) -> None:
    await ui.reply_ui(
        message,
        _providers_text(services),
        await admin_menu(services),
        db=services.db,
    )


@router.message(Command("cancel_order"))
async def cancel_order(message: Message, services: Services) -> None:
    if services.tribute is None:
        await ui.reply_ui(message, "❌ Tribute не настроен.", db=services.db)
        return
    parts = (message.text or "").split()
    if len(parts) != 2:
        await ui.reply_ui(
            message, "Формат: <code>/cancel_order ORDER_UUID</code>", db=services.db
        )
        return
    order_uuid = parts[1].strip()
    try:
        await services.tribute.cancel_order(order_uuid)
    except TributeError as exc:
        await ui.reply_ui(
            message, f"❌ Tribute вернул ошибку: <code>{exc}</code>", db=services.db
        )
        return
    order = await repo.get_order_by_uuid(services.db, order_uuid)
    if order is not None:
        await repo.set_order_auto_renew(services.db, int(order["id"]), False)
    await ui.reply_ui(
        message, "✅ Автопродление отключено на стороне Tribute.", db=services.db
    )


@router.message(Command("addpromo"))
async def add_promo(message: Message, services: Services) -> None:
    parts = (message.text or "").split(maxsplit=4)
    if len(parts) < 4:
        await ui.reply_ui(
            message,
            "Формат: <code>/addpromo КОД days|discount|fixed ЗНАЧЕНИЕ [ЛИМИТ]</code>\n\n"
            "Примеры:\n"
            "<code>/addpromo START7 days 7</code> — +7 дней доступа\n"
            "<code>/addpromo SALE20 discount 20 100</code> — скидка 20% на 100 использований\n"
            "<code>/addpromo IMAGOY fixed 0.99</code> — скидка $0.99\n\n"
            "Удобнее через админку: 🎟 Промокоды → ➕ Добавить промокод.",
            db=services.db,
        )
        return
    _, code, kind, value_raw = parts[:4]
    max_uses_raw = parts[4] if len(parts) > 4 else "0"
    if kind not in {"days", "discount", "fixed"}:
        await ui.reply_ui(
            message,
            "❌ Тип: <code>days</code>, <code>discount</code> или <code>fixed</code>.",
            db=services.db,
        )
        return
    try:
        value = (
            parse_price_to_minor(value_raw)
            if kind == "fixed"
            else int(value_raw)
        )
        max_uses = max(0, int(max_uses_raw))
    except (ValueError, ArithmeticError):
        await ui.reply_ui(message, "❌ Значение и лимит должны быть числами.", db=services.db)
        return
    if kind == "days" and not 1 <= value <= 3650:
        await ui.reply_ui(message, "❌ Дней должно быть от 1 до 3650.", db=services.db)
        return
    if kind == "discount" and not 1 <= value <= 100:
        await ui.reply_ui(message, "❌ Скидка должна быть от 1 до 100%.", db=services.db)
        return
    if kind == "fixed" and value <= 0:
        await ui.reply_ui(message, "❌ Скидка должна быть больше нуля.", db=services.db)
        return
    await repo.add_promo(
        services.db,
        code=code,
        kind=kind,
        value=value,
        max_uses=max_uses,
    )
    label = _promo_reward_label(kind, value)
    await ui.reply_ui(
        message,
        f"✅ Промокод <code>{code.upper()}</code> создан: {label}"
        + (f", лимит {max_uses}" if max_uses else ", без лимита"),
        db=services.db,
    )


@router.message(Command("delpromo"))
async def del_promo(message: Message, services: Services) -> None:
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await ui.reply_ui(message, "Формат: <code>/delpromo КОД</code>", db=services.db)
        return
    ok = await repo.deactivate_promo(services.db, parts[1].strip())
    await ui.reply_ui(
        message,
        "✅ Промокод отключён." if ok else "❌ Такой промокод не найден.",
        db=services.db,
    )


async def _promos_text(services: Services) -> str:
    rows = await repo.list_promos(services.db)
    if not rows:
        return (
            "🎟 <b>Промокоды</b>\n\n"
            "Пока пусто. Нажми «➕ Добавить промокод» — мастер всё спросит."
        )
    lines = ["🎟 <b>Промокоды</b>\n"]
    for row in rows:
        state = "✅" if row["active"] else "⛔"
        kind = _promo_reward_label(str(row["kind"]), int(row["value"]))
        limit = f" / {row['max_uses']}" if row["max_uses"] else ""
        expiry = (
            f" · до {format_until(int(row['expires_at']))}"
            if row["expires_at"]
            else ""
        )
        lines.append(
            f"{state} <code>{row['code']}</code> · {kind} · "
            f"использован {row['uses']}{limit}{expiry}"
        )
    return "\n".join(lines)


def _promo_reward_label(kind: str, value: int) -> str:
    if kind == "days":
        return f"+{value} дн."
    if kind == "discount":
        return f"−{value}%"
    if kind == "fixed":
        return f"−${value / 100:.2f}"
    return str(value)


def _promo_cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="⬅️ Отмена",
                    callback_data="admin:promo:add:cancel",
                )
            ]
        ]
    )


def _promo_type_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🎁 Дни доступа",
                    callback_data="admin:promo:type:days",
                    style="primary",
                )
            ],
            [
                InlineKeyboardButton(
                    text="% Скидка в процентах",
                    callback_data="admin:promo:type:discount",
                    style="primary",
                )
            ],
            [
                InlineKeyboardButton(
                    text="$ Скидка в долларах",
                    callback_data="admin:promo:type:fixed",
                    style="success",
                )
            ],
            [
                InlineKeyboardButton(
                    text="⬅️ Отмена",
                    callback_data="admin:promo:add:cancel",
                )
            ],
        ]
    )


def _promo_expiry_keyboard() -> InlineKeyboardMarkup:
    options = [
        ("1 час", 3600),
        ("24 часа", 86_400),
        ("4 дня", 4 * 86_400),
        ("7 дней", 7 * 86_400),
        ("30 дней", 30 * 86_400),
        ("Без срока", 0),
    ]
    rows = []
    for idx in range(0, len(options), 2):
        rows.append(
            [
                InlineKeyboardButton(
                    text=text, callback_data=f"admin:promo:exp:{seconds}"
                )
                for text, seconds in options[idx : idx + 2]
            ]
        )
    rows.append(
        [InlineKeyboardButton(text="⬅️ Отмена", callback_data="admin:promo:add:cancel")]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _promo_limit_keyboard() -> InlineKeyboardMarkup:
    options = [("1", 1), ("5", 5), ("10", 10), ("100", 100), ("Без лимита", 0)]
    rows = []
    for idx in range(0, len(options), 2):
        rows.append(
            [
                InlineKeyboardButton(
                    text=text, callback_data=f"admin:promo:limit:{limit}"
                )
                for text, limit in options[idx : idx + 2]
            ]
        )
    rows.append(
        [InlineKeyboardButton(text="⬅️ Отмена", callback_data="admin:promo:add:cancel")]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _promos_keyboard(services: Services) -> InlineKeyboardMarkup:
    rows = []
    for promo in await repo.list_promos(services.db):
        if promo["active"]:
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"🔗 {promo['code']}",
                        callback_data=f"admin:promo:link:{promo['code']}",
                        style="primary",
                    ),
                    InlineKeyboardButton(
                        text=f"🗑 {promo['code']}",
                        callback_data=f"admin:promo:del:{promo['code']}",
                        style="danger",
                    ),
                ]
            )
    rows.append(
        [
            InlineKeyboardButton(
                text="➕ Добавить промокод",
                callback_data="admin:promo:add",
                style="success",
            )
        ]
    )
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:stats")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == "admin:promos")
async def promos_callback(callback: CallbackQuery, services: Services) -> None:
    await ui.reply_ui(
        callback,
        await _promos_text(services),
        await _promos_keyboard(services),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:promo:link:"))
async def promo_link_callback(callback: CallbackQuery, services: Services) -> None:
    code = (callback.data or "").split(":", 3)[3]
    promo = await repo.get_promo(services.db, code)
    if promo is None:
        await callback.answer("Промокод не найден", show_alert=True)
        return
    username = await repo.get_setting(
        services.db, "bot_username"
    ) or getattr(services.config, "bot_username", "")
    if not username:
        await callback.answer("Не задан BOT_USERNAME", show_alert=True)
        return
    link = f"https://t.me/{username}?start=promo_{promo['code']}"
    await ui.reply_ui(
        callback,
        f"🔗 <b>Ссылка на промокод {promo['code']}</b>\n\n"
        f"<code>{link}</code>\n\n"
        "Отправь её покупателю — промокод применится автоматически при открытии.",
        InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="⬅️ К промокодам", callback_data="admin:promos"
                    )
                ]
            ]
        ),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:promo:del:"))
async def promo_deactivate_callback(
    callback: CallbackQuery, services: Services
) -> None:
    code = callback.data.split(":", 3)[3]
    ok = await repo.deactivate_promo(services.db, code)
    await callback.answer("Промокод отключён" if ok else "Промокод не найден")
    await ui.reply_ui(
        callback,
        await _promos_text(services),
        await _promos_keyboard(services),
        db=services.db,
        edit=True,
    )


@router.callback_query(F.data == "admin:promo:add")
async def promo_add_start(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    await state.clear()
    await state.set_state(AdminPromoStates.code)
    await ui.reply_ui(
        callback,
        "➕ <b>Новый промокод</b>\n\n"
        "Шаг 1 из 4: отправь код одним сообщением.\n"
        "Например: <code>IMAGOY</code>",
        _promo_cancel_keyboard(),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.message(AdminPromoStates.code, F.text)
async def promo_add_code(
    message: Message, state: FSMContext, services: Services
) -> None:
    code = (message.text or "").strip().upper()
    valid = (
        2 <= len(code) <= 32
        and code.replace("_", "").replace("-", "").isalnum()
    )
    if not valid:
        await ui.reply_ui(
            message,
            "❌ Код должен быть 2–32 символа: буквы, цифры, <code>_</code> или <code>-</code>.\n\n"
            "Отправь код ещё раз.",
            _promo_cancel_keyboard(),
            db=services.db,
        )
        return
    await state.update_data(code=code)
    await state.set_state(None)
    await ui.reply_ui(
        message,
        f"Код: <code>{code}</code>\n\n"
        "Шаг 2 из 4: что даёт промокод?",
        _promo_type_keyboard(),
        db=services.db,
    )


@router.callback_query(F.data.startswith("admin:promo:type:"))
async def promo_add_type(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    kind = (callback.data or "").rsplit(":", 1)[-1]
    data = await state.get_data()
    if not data.get("code") or kind not in {"days", "discount", "fixed"}:
        await callback.answer("Сессия истекла, начни заново", show_alert=True)
        return
    await state.update_data(kind=kind)
    await state.set_state(AdminPromoStates.value)
    prompts = {
        "days": "Шаг 3 из 4: сколько дней доступа?\n"
        "Отправь число, например <code>7</code>.",
        "discount": "Шаг 3 из 4: сколько процентов скидки?\n"
        "Отправь число от 1 до 100, например <code>20</code>.",
        "fixed": "Шаг 3 из 4: какая скидка в долларах?\n"
        "Отправь число, например <code>0.99</code>.",
    }
    await ui.reply_ui(
        callback,
        prompts[kind],
        _promo_cancel_keyboard(),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.message(AdminPromoStates.value, F.text)
async def promo_add_value(
    message: Message, state: FSMContext, services: Services
) -> None:
    data = await state.get_data()
    kind = str(data.get("kind") or "")
    raw = (message.text or "").strip()
    try:
        if kind == "fixed":
            value = parse_price_to_minor(raw)
            if value > 1_000_000:
                raise ValueError
        else:
            value = int(raw)
        if kind == "days" and not 1 <= value <= 3650:
            raise ValueError
        if kind == "discount" and not 1 <= value <= 100:
            raise ValueError
    except (ValueError, ArithmeticError):
        await ui.reply_ui(
            message,
            "❌ Некорректное значение. Отправь число ещё раз.",
            _promo_cancel_keyboard(),
            db=services.db,
        )
        return
    await state.update_data(value=value)
    await state.set_state(None)
    await ui.reply_ui(
        message,
        "Шаг 4 из 4: сколько действует промокод?",
        _promo_expiry_keyboard(),
        db=services.db,
    )


@router.callback_query(F.data.startswith("admin:promo:exp:"))
async def promo_add_expiry(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    data = await state.get_data()
    if not data.get("code") or not data.get("kind") or "value" not in data:
        await callback.answer("Сессия истекла, начни заново", show_alert=True)
        return
    try:
        seconds = int((callback.data or "").rsplit(":", 1)[-1])
    except ValueError:
        await callback.answer("Некорректный срок", show_alert=True)
        return
    await state.update_data(expires_seconds=seconds)
    await ui.reply_ui(
        callback,
        "Последний шаг: лимит использований?",
        _promo_limit_keyboard(),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:promo:limit:"))
async def promo_add_finish(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    data = await state.get_data()
    code = str(data.get("code") or "")
    kind = str(data.get("kind") or "")
    if not code or kind not in {"days", "discount", "fixed"} or "value" not in data:
        await callback.answer("Сессия истекла, начни заново", show_alert=True)
        return
    try:
        max_uses = int((callback.data or "").rsplit(":", 1)[-1])
    except ValueError:
        await callback.answer("Некорректный лимит", show_alert=True)
        return
    seconds = int(data.get("expires_seconds") or 0)
    expires_at = now_ts() + seconds if seconds else None
    value = int(data["value"])
    await repo.add_promo(
        services.db,
        code=code,
        kind=kind,
        value=value,
        max_uses=max(0, max_uses),
        expires_at=expires_at,
    )
    await state.clear()
    label = _promo_reward_label(kind, value)
    expiry = f", до {format_until(expires_at)}" if expires_at else ", без срока"
    limit = f", лимит {max_uses}" if max_uses else ", без лимита"
    username = await repo.get_setting(
        services.db, "bot_username"
    ) or getattr(services.config, "bot_username", "")
    link_line = (
        f"\n\n🔗 <code>https://t.me/{username}?start=promo_{code}</code>"
        if username
        else ""
    )
    await ui.reply_ui(
        callback,
        f"✅ <b>Промокод создан</b>\n\n"
        f"<code>{code}</code> · {label}{expiry}{limit}{link_line}",
        await _promos_keyboard(services),
        db=services.db,
        edit=True,
    )
    await callback.answer("Промокод создан")


@router.callback_query(F.data == "admin:promo:add:cancel")
async def promo_add_cancel(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    await state.clear()
    await ui.reply_ui(
        callback,
        await _promos_text(services),
        await _promos_keyboard(services),
        db=services.db,
        edit=True,
    )
    await callback.answer("Отменено")


@router.message(Command("promos"))
async def promos(message: Message, services: Services) -> None:
    await ui.reply_ui(
        message,
        await _promos_text(services),
        await _promos_keyboard(services),
        db=services.db,
    )


@router.message(Command("addkey"))
async def add_key(message: Message, services: Services) -> None:
    parts = (message.text or "").split(maxsplit=3)
    if len(parts) < 4:
        await ui.reply_ui(
            message,
            "Формат: <code>/addkey 20 USD Azure GPT API | Ключ Azure OpenAI с балансом $180</code>",
            db=services.db,
        )
        return
    _, price_raw, currency_raw, rest = parts
    title_raw, _, desc_raw = rest.partition("|")
    title = title_raw.strip()
    description = desc_raw.strip()
    currency = currency_raw.strip().upper()
    try:
        float(price_raw.replace(",", "."))
    except ValueError:
        await ui.reply_ui(message, "❌ Цена должна быть числом.", db=services.db)
        return
    if not title:
        await ui.reply_ui(message, "❌ Нужно название товара.", db=services.db)
        return
    if len(currency) != 3 or not currency.isalpha():
        await ui.reply_ui(message, "❌ Валюта — три буквы, например USD.", db=services.db)
        return

    offer_id = await repo.add_key_offer(
        services.db,
        title=title,
        description=description,
        price=price_raw,
        currency=currency,
        payments=getattr(services.config, "key_offer_payments", ""),
    )
    await ui.reply_ui(
        message,
        f"✅ Ключ <code>#{offer_id}</code> добавлен: "
        f"<b>{html.escape(title)}</b> — {html.escape(price_raw)} {currency}\n\n"
        f"Список: <code>/keys</code> · скрыть: <code>/delkey {offer_id}</code>",
        db=services.db,
    )


@router.message(Command("editkey"))
async def edit_key(message: Message, services: Services) -> None:
    parts = (message.text or "").split(maxsplit=4)
    if len(parts) < 5:
        await ui.reply_ui(
            message,
            "Формат: <code>/editkey 1 15 USD Azure GPT API | Новое описание</code>",
            db=services.db,
        )
        return
    _, id_raw, price_raw, currency_raw, rest = parts
    try:
        offer_id = int(id_raw)
    except ValueError:
        await ui.reply_ui(message, "❌ ID должен быть числом.", db=services.db)
        return
    title_raw, _, desc_raw = rest.partition("|")
    title = title_raw.strip()
    description = desc_raw.strip()
    currency = currency_raw.strip().upper()
    try:
        float(price_raw.replace(",", "."))
    except ValueError:
        await ui.reply_ui(message, "❌ Цена должна быть числом.", db=services.db)
        return
    if not title:
        await ui.reply_ui(message, "❌ Нужно название товара.", db=services.db)
        return
    if len(currency) != 3 or not currency.isalpha():
        await ui.reply_ui(message, "❌ Валюта — три буквы, например USD.", db=services.db)
        return
    ok = await repo.update_key_offer(
        services.db,
        offer_id,
        title=title,
        description=description,
        price=price_raw,
        currency=currency,
    )
    if not ok:
        await ui.reply_ui(message, "❌ Ключ не найден.", db=services.db)
        return
    await ui.reply_ui(
        message,
        f"✅ Ключ <code>#{offer_id}</code> обновлён: "
        f"<b>{html.escape(title)}</b> — {html.escape(price_raw)} {currency}",
        db=services.db,
    )


@router.message(Command("keys"))
async def list_keys(message: Message, services: Services) -> None:
    await _show_keys(message, services)


@router.message(Command("delkey"))
async def del_key(message: Message, services: Services) -> None:
    parts = (message.text or "").split()
    if len(parts) < 2:
        await ui.reply_ui(
            message, "Формат: <code>/delkey ID</code>", db=services.db
        )
        return
    try:
        offer_id = int(parts[1])
    except ValueError:
        await ui.reply_ui(message, "❌ ID должен быть числом.", db=services.db)
        return
    ok = await repo.deactivate_key_offer(services.db, offer_id)
    if not ok:
        await ui.reply_ui(message, "❌ Ключ не найден.", db=services.db)
        return
    await ui.reply_ui(
        message, f"✅ Ключ <code>#{offer_id}</code> скрыт.", db=services.db
    )


async def _teaser_text(services: Services) -> str:
    if services.teaser is None:
        return "📣 <b>Тизер</b>\n\nТизер не инициализирован."
    enabled = await services.teaser.is_enabled()
    llm = await services.teaser.llm_enabled()
    balance = await repo.get_setting(services.db, "teaser_balance")
    max_chars = getattr(services.config, "teaser_summary_chars", 100)
    thread = getattr(services.config, "teaser_source_thread_id", None)
    return (
        "📣 <b>Тизер-канал</b>\n\n"
        f"Канал: <code>{services.config.teaser_channel_id or 'не задан'}</code>\n"
        f"Источник: <code>{services.config.teaser_source_id}</code>"
        f"{f' · топик {thread}' if thread else ''}\n"
        f"Статус: <b>{'ВКЛ' if enabled else 'ВЫКЛ'}</b>\n"
        f"LLM: <b>{'ВКЛ' if llm else 'ВЫКЛ'}</b> · до {max_chars} симв.\n"
        f"Баланс клуба: <b>${balance or '—'}</b>"
    )


async def _teaser_keyboard(services: Services) -> InlineKeyboardMarkup:
    enabled = (
        await services.teaser.is_enabled() if services.teaser else False
    )
    llm = await services.teaser.llm_enabled() if services.teaser else False
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"📣 Тизер: {'ВКЛ' if enabled else 'ВЫКЛ'}",
                    callback_data="admin:teaser:toggle",
                    style="success" if enabled else "danger",
                ),
                InlineKeyboardButton(
                    text=f"🧠 LLM: {'ВКЛ' if llm else 'ВЫКЛ'}",
                    callback_data="admin:teaser:llm",
                    style="success" if llm else "danger",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="💰 Баланс",
                    callback_data="admin:teaser:balance",
                ),
                InlineKeyboardButton(
                    text="📊 Дайджест",
                    callback_data="admin:teaser:digest",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🧪 Тест key",
                    callback_data="admin:teaser:test:key",
                ),
                InlineKeyboardButton(
                    text="🧪 Тест abuse",
                    callback_data="admin:teaser:test:abuse",
                ),
            ],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:stats")],
        ]
    )


async def _show_teaser(
    target: CallbackQuery | Message, services: Services, *, edit: bool = False
) -> None:
    await ui.reply_ui(
        target,
        await _teaser_text(services),
        await _teaser_keyboard(services),
        db=services.db,
        edit=edit,
    )


@router.callback_query(F.data == "admin:teaser")
async def teaser_callback(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    await state.clear()
    await _show_teaser(callback, services, edit=True)
    await callback.answer()


@router.callback_query(F.data == "admin:teaser:toggle")
async def teaser_toggle_callback(
    callback: CallbackQuery, services: Services
) -> None:
    enabled = await services.teaser.is_enabled()
    await repo.set_setting(
        services.db, "teaser_enabled", "0" if enabled else "1"
    )
    await _show_teaser(callback, services, edit=True)
    await callback.answer("Тизер выключен" if enabled else "Тизер включён")


@router.callback_query(F.data == "admin:teaser:llm")
async def teaser_llm_callback(
    callback: CallbackQuery, services: Services
) -> None:
    enabled = await services.teaser.llm_enabled()
    await repo.set_setting(
        services.db, "teaser_llm_enabled", "0" if enabled else "1"
    )
    await _show_teaser(callback, services, edit=True)
    await callback.answer("LLM выключен" if enabled else "LLM включён")


@router.callback_query(F.data == "admin:teaser:balance")
async def teaser_balance_start(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    await state.set_state(AdminTeaserStates.balance)
    await ui.reply_ui(
        callback,
        "💰 Введи «баланс клуба» в USD числом, например <code>1500</code>:",
        _fsm_cancel("admin:teaser"),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.message(AdminTeaserStates.balance)
async def teaser_balance_set(
    message: Message, state: FSMContext, services: Services
) -> None:
    raw = (message.text or "").strip().replace(",", ".")
    try:
        value = float(raw)
    except ValueError:
        value = -1
    if value < 0:
        await ui.reply_ui(
            message,
            "❌ Нужно неотрицательное число. Напиши ещё раз:",
            _fsm_cancel("admin:teaser"),
            db=services.db,
        )
        return
    await services.teaser.set_balance(value)
    await state.clear()
    await _show_teaser(message, services)


@router.callback_query(F.data == "admin:teaser:digest")
async def teaser_digest_callback(
    callback: CallbackQuery, services: Services
) -> None:
    text = await services.teaser.daily_digest()
    await callback.answer(
        "Дайджест отправлен" if text else "Тизер выключен или не настроен",
        show_alert=True,
    )


@router.callback_query(F.data.startswith("admin:teaser:test:"))
async def teaser_test_callback(
    callback: CallbackQuery, services: Services
) -> None:
    kind = callback.data.rsplit(":", 1)[-1]
    if kind not in {"key", "abuse"}:
        await callback.answer("Неизвестный тип", show_alert=True)
        return
    try:
        await services.teaser.send_test(kind)
    except Exception as exc:  # noqa: BLE001
        await callback.answer(f"Ошибка: {exc}", show_alert=True)
        return
    await callback.answer("Тестовый тизер отправлен")


def _users_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="👥 Все купившие",
                    callback_data="admin:users:buyers",
                    style="primary",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🎁 Выдать доступ",
                    callback_data="admin:user:grant",
                    style="success",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🚫 Отозвать доступ",
                    callback_data="admin:user:revoke",
                    style="danger",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔍 Проверить пользователя",
                    callback_data="admin:user:check",
                )
            ],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:stats")],
        ]
    )


async def _users_text(services: Services) -> str:
    return (
        "👤 <b>Пользователи</b>\n\n"
        "Выдай или отзови доступ вручную либо проверь подписку по Telegram ID."
    )


@router.callback_query(F.data == "admin:users")
async def users_callback(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    await state.clear()
    await ui.reply_ui(
        callback,
        await _users_text(services),
        _users_keyboard(),
        db=services.db,
        edit=True,
    )
    await callback.answer()


BUYERS_PAGE_SIZE = 8


def _buyer_name(row) -> str:
    if row["first_name"]:
        return str(row["first_name"])
    if row["username"]:
        return "@" + str(row["username"])
    return str(row["user_id"])


def _buyer_until_text(until: int) -> str:
    return f"до {format_until(until)}" if until > now_ts() else "истёк"


async def _buyer_card_text(services: Services, user_id: int) -> str:
    user = await repo.get_user(services.db, user_id)
    member = await repo.get_member(services.db, user_id)
    entitlements = await repo.entitlements_for_user(services.db, user_id)
    until = await repo.access_until(services.db, user_id)
    name = html.escape(str(user["first_name"])) if user and user["first_name"] else "—"
    username = (
        "@" + html.escape(str(user["username"]))
        if user and user["username"]
        else "—"
    )
    origin = html.escape(str(member["origin"])) if member else "unknown"
    in_chat = "да" if member and member["in_chat"] else "нет"
    status = (
        f"✅ активен до <b>{format_until(until)}</b>"
        if until > now_ts()
        else "⛔ истёк"
    )
    lines = [
        f"👤 <b>{name}</b> · <code>{user_id}</code>",
        f"🔗 {username}",
        f"📅 {status}",
        f"👥 В чате: {in_chat} · origin: {origin}",
        f"📦 Периодов: {len(entitlements)}",
    ]
    if entitlements:
        lines.append("")
        for ent in entitlements[:6]:
            lines.append(
                f"• {html.escape(str(ent['source']))} — "
                f"до {format_until(int(ent['ends_at']))}"
            )
    return "\n".join(lines)


def _buyer_card_keyboard(user_id: int, page: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="➕ 7 дней",
                    callback_data=f"admin:buyer:extend:{user_id}:7:{page}",
                    style="success",
                ),
                InlineKeyboardButton(
                    text="➕ 30 дней",
                    callback_data=f"admin:buyer:extend:{user_id}:30:{page}",
                    style="success",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="➕ 90 дней",
                    callback_data=f"admin:buyer:extend:{user_id}:90:{page}",
                    style="success",
                ),
                InlineKeyboardButton(
                    text="✏️ Другое",
                    callback_data=f"admin:buyer:custom:{user_id}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🔔 Уведомить",
                    callback_data=f"admin:buyer:notify:{user_id}",
                ),
                InlineKeyboardButton(
                    text="🚫 Отозвать",
                    callback_data=f"admin:buyer:revoke:{user_id}",
                    style="danger",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="⬅️ Назад",
                    callback_data=f"admin:users:buyers:{page}",
                )
            ],
        ]
    )


async def _buyers_page(
    services: Services, page: int
) -> tuple[str, InlineKeyboardMarkup]:
    total = await repo.count_buyers(services.db)
    pages = max(1, (total + BUYERS_PAGE_SIZE - 1) // BUYERS_PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    rows_data = await repo.list_buyers(
        services.db,
        limit=BUYERS_PAGE_SIZE,
        offset=page * BUYERS_PAGE_SIZE,
    )
    rows = []
    for row in rows_data:
        until = int(row["access_until"])
        icon = "✅" if until > now_ts() else "⛔"
        name = _buyer_name(row)[:24]
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{icon} {name} · {_buyer_until_text(until)}",
                    callback_data=f"admin:buyer:view:{row['user_id']}:{page}",
                    style="primary",
                )
            ]
        )
    nav = []
    if page > 0:
        nav.append(
            InlineKeyboardButton(
                text="◀️", callback_data=f"admin:users:buyers:{page - 1}"
            )
        )
    if page < pages - 1:
        nav.append(
            InlineKeyboardButton(
                text="▶️", callback_data=f"admin:users:buyers:{page + 1}"
            )
        )
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:users")])
    text = (
        "👥 <b>Купившие</b>\n\n"
        f"Всего: <b>{total}</b>\n"
        f"Страница <b>{page + 1}/{pages}</b>\n\n"
        "Нажми на пользователя, чтобы продлить дни, уведомить или отозвать доступ."
    )
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == "admin:users:buyers")
async def buyers_callback(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    await state.clear()
    text, keyboard = await _buyers_page(services, 0)
    await ui.reply_ui(callback, text, keyboard, db=services.db, edit=True)
    await callback.answer()


@router.callback_query(F.data.startswith("admin:users:buyers:"))
async def buyers_page_callback(
    callback: CallbackQuery, services: Services
) -> None:
    try:
        page = int(callback.data.split(":")[3])
    except (IndexError, ValueError):
        page = 0
    text, keyboard = await _buyers_page(services, page)
    await ui.reply_ui(callback, text, keyboard, db=services.db, edit=True)
    await callback.answer()


@router.callback_query(F.data.startswith("admin:buyer:view:"))
async def buyer_view_callback(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    await state.clear()
    parts = callback.data.split(":")
    try:
        user_id, page = int(parts[3]), int(parts[4])
    except (IndexError, ValueError):
        await callback.answer("Некорректный пользователь", show_alert=True)
        return
    await ui.reply_ui(
        callback,
        await _buyer_card_text(services, user_id),
        _buyer_card_keyboard(user_id, page),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:buyer:extend:"))
async def buyer_extend_callback(
    callback: CallbackQuery, services: Services
) -> None:
    parts = callback.data.split(":")
    try:
        user_id, days, page = int(parts[3]), int(parts[4]), int(parts[5])
    except (IndexError, ValueError):
        await callback.answer("Некорректные данные", show_alert=True)
        return
    if days <= 0 or days > 3650:
        await callback.answer("Некорректный срок", show_alert=True)
        return
    try:
        await services.access.grant_manual(
            user_id, days, admin_id=callback.from_user.id
        )
    except Exception as exc:  # noqa: BLE001
        await callback.answer(f"Ошибка: {exc}", show_alert=True)
        return
    await ui.reply_ui(
        callback,
        await _buyer_card_text(services, user_id),
        _buyer_card_keyboard(user_id, page),
        db=services.db,
        edit=True,
    )
    await callback.answer(f"Продлено на {days} дн.")


@router.callback_query(F.data.startswith("admin:buyer:custom:"))
async def buyer_custom_callback(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    try:
        user_id = int(callback.data.split(":")[3])
    except (IndexError, ValueError):
        await callback.answer("Некорректный пользователь", show_alert=True)
        return
    await state.set_state(AdminUserStates.grant_days)
    await state.update_data(user_id=user_id, buyer=True)
    await ui.reply_ui(
        callback,
        f"На сколько дней продлить <code>{user_id}</code>?",
        _fsm_cancel(f"admin:buyer:view:{user_id}:0"),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:buyer:notify:"))
async def buyer_notify_callback(
    callback: CallbackQuery, services: Services
) -> None:
    try:
        user_id = int(callback.data.split(":")[3])
    except (IndexError, ValueError):
        await callback.answer("Некорректный пользователь", show_alert=True)
        return
    until = await repo.access_until(services.db, user_id)
    text = (
        "🔔 <b>Напоминание</b>\n\n"
        + (
            f"Твоя подписка активна до <b>{format_until(until)}</b>."
            if until > now_ts()
            else "Подписка закончилась. Продлить можно в /start."
        )
    )
    try:
        await ui.render_and_send(services.bot, user_id, text, db=services.db)
    except Exception as exc:  # noqa: BLE001
        await callback.answer(f"Не отправлено: {exc}", show_alert=True)
        return
    await callback.answer("Уведомление отправлено")


@router.callback_query(F.data.startswith("admin:buyer:revoke:"))
async def buyer_revoke_callback(
    callback: CallbackQuery, services: Services
) -> None:
    try:
        user_id = int(callback.data.split(":")[3])
    except (IndexError, ValueError):
        await callback.answer("Некорректный пользователь", show_alert=True)
        return
    ok = await services.access.revoke_user(user_id)
    await ui.reply_ui(
        callback,
        await _buyer_card_text(services, user_id),
        _buyer_card_keyboard(user_id, 0),
        db=services.db,
        edit=True,
    )
    await callback.answer("Доступ отозван" if ok else "Нечего отзывать")


@router.callback_query(F.data == "admin:user:grant")
async def user_grant_start(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    await state.set_state(AdminUserStates.grant_id)
    await ui.reply_ui(
        callback,
        "🎁 <b>Выдать доступ</b>\n\n"
        "Пришли Telegram ID пользователя (числом):",
        _fsm_cancel("admin:users"),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.message(AdminUserStates.grant_id)
async def user_grant_id(
    message: Message, state: FSMContext, services: Services
) -> None:
    try:
        user_id = int((message.text or "").strip())
    except ValueError:
        await ui.reply_ui(
            message,
            "❌ Нужен числовой ID. Попробуй ещё раз:",
            _fsm_cancel("admin:users"),
            db=services.db,
        )
        return
    await state.update_data(user_id=user_id)
    await state.set_state(AdminUserStates.grant_days)
    await ui.reply_ui(
        message,
        "На сколько дней выдать доступ? Например <code>30</code>:",
        _fsm_cancel("admin:users"),
        db=services.db,
    )


@router.message(AdminUserStates.grant_days)
async def user_grant_days(
    message: Message, state: FSMContext, services: Services
) -> None:
    try:
        days = int((message.text or "").strip())
    except ValueError:
        days = 0
    data = await state.get_data()
    buyer = bool(data.get("buyer"))
    user_id = int(data.get("user_id") or 0)
    back = f"admin:buyer:view:{user_id}:0" if buyer else "admin:users"
    if days <= 0:
        await ui.reply_ui(
            message,
            "❌ Дней должно быть больше нуля. Попробуй ещё раз:",
            _fsm_cancel(back),
            db=services.db,
        )
        return
    await state.clear()
    try:
        until = await services.access.grant_manual(
            user_id, days, admin_id=message.from_user.id
        )
    except Exception as exc:  # noqa: BLE001
        await ui.reply_ui(
            message,
            f"❌ Не удалось выдать доступ: {exc}",
            _users_keyboard(),
            db=services.db,
        )
        return
    if buyer:
        await ui.reply_ui(
            message,
            await _buyer_card_text(services, user_id),
            _buyer_card_keyboard(user_id, 0),
            db=services.db,
        )
        return
    await ui.reply_ui(
        message,
        f"✅ Доступ выдан <code>{user_id}</code> до <b>{format_until(until)}</b>.",
        _users_keyboard(),
        db=services.db,
    )


@router.callback_query(F.data == "admin:user:revoke")
async def user_revoke_start(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    await state.set_state(AdminUserStates.revoke_id)
    await ui.reply_ui(
        callback,
        "🚫 <b>Отозвать доступ</b>\n\n"
        "Пришли Telegram ID пользователя (числом):",
        _fsm_cancel("admin:users"),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.message(AdminUserStates.revoke_id)
async def user_revoke_id(
    message: Message, state: FSMContext, services: Services
) -> None:
    try:
        user_id = int((message.text or "").strip())
    except ValueError:
        await ui.reply_ui(
            message,
            "❌ Нужен числовой ID. Попробуй ещё раз:",
            _fsm_cancel("admin:users"),
            db=services.db,
        )
        return
    await state.clear()
    ok = await services.access.revoke_user(user_id)
    await ui.reply_ui(
        message,
        f"✅ Доступ отозван у <code>{user_id}</code>."
        if ok
        else f"ℹ️ У <code>{user_id}</code> нечего отзывать.",
        _users_keyboard(),
        db=services.db,
    )


@router.callback_query(F.data == "admin:user:check")
async def user_check_start(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    await state.set_state(AdminUserStates.check_id)
    await ui.reply_ui(
        callback,
        "🔍 <b>Проверка пользователя</b>\n\n"
        "Пришли Telegram ID (числом):",
        _fsm_cancel("admin:users"),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.message(AdminUserStates.check_id)
async def user_check_id(
    message: Message, state: FSMContext, services: Services
) -> None:
    try:
        user_id = int((message.text or "").strip())
    except ValueError:
        await ui.reply_ui(
            message,
            "❌ Нужен числовой ID. Попробуй ещё раз:",
            _fsm_cancel("admin:users"),
            db=services.db,
        )
        return
    await state.clear()
    user = await repo.get_user(services.db, user_id)
    until = await repo.access_until(services.db, user_id)
    member = await repo.get_member(services.db, user_id)
    entitlements = await repo.entitlements_for_user(services.db, user_id)
    lines = [f"👤 <b>Пользователь</b> <code>{user_id}</code>"]
    if user is not None:
        name = " ".join(
            part for part in (user["first_name"], f"@{user['username']}" if user["username"] else "") if part
        )
        if name:
            lines.append(html.escape(name))
    lines.append(
        f"📅 Доступ: {'до ' + format_until(until) if until > now_ts() else 'нет'}"
    )
    if member is not None:
        lines.append(
            f"👥 В чате: {'да' if member['in_chat'] else 'нет'} · origin: {member['origin']}"
        )
    if entitlements:
        lines.append("\n<b>Подписки:</b>")
        for ent in entitlements[:10]:
            lines.append(
                f"• {html.escape(str(ent['source']))} — до {format_until(ent['ends_at'])}"
            )
    else:
        lines.append("\nПодписок нет.")
    await ui.reply_ui(message, "\n".join(lines), _users_keyboard(), db=services.db)


@router.message(Command("teaser"))
async def teaser_status(message: Message, services: Services) -> None:
    parts = (message.text or "").split()
    if len(parts) > 1 and parts[1].lower() in {"on", "off"}:
        enabled = parts[1].lower() == "on"
        await repo.set_setting(
            services.db, "teaser_enabled", "1" if enabled else "0"
        )
        await ui.reply_ui(
            message,
            f"📣 Тизер-канал: <b>{'ВКЛ' if enabled else 'ВЫКЛ'}</b>",
            db=services.db,
        )
        return
    await _show_teaser(message, services)


@router.message(Command("teaser_llm"))
async def teaser_llm(message: Message, services: Services) -> None:
    parts = (message.text or "").split()
    if len(parts) > 1 and parts[1].lower() in {"on", "off"}:
        enabled = parts[1].lower() == "on"
        await repo.set_setting(
            services.db, "teaser_llm_enabled", "1" if enabled else "0"
        )
        await ui.reply_ui(
            message,
            f"🧠 LLM-тизер: <b>{'ВКЛ' if enabled else 'ВЫКЛ'}</b>",
            db=services.db,
        )
        return
    enabled = await services.teaser.llm_enabled()
    max_chars = getattr(services.config, "teaser_summary_chars", 100)
    await ui.reply_ui(
        message,
        f"🧠 LLM-тизер: <b>{'ВКЛ' if enabled else 'ВЫКЛ'}</b> · до {max_chars} симв.\n"
        "Формат: <code>/teaser_llm on|off</code>",
        db=services.db,
    )


@router.message(Command("teaser_balance"))
async def teaser_balance(message: Message, services: Services) -> None:
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await ui.reply_ui(
            message, "Формат: <code>/teaser_balance 1500</code>", db=services.db
        )
        return
    try:
        value = float(parts[1].replace(",", "."))
    except ValueError:
        await ui.reply_ui(message, "❌ Баланс должен быть числом.", db=services.db)
        return
    await services.teaser.set_balance(value)
    await ui.reply_ui(
        message, f"💰 Баланс тизера: <b>${value:.2f}</b>", db=services.db
    )


@router.message(Command("teaser_digest"))
async def teaser_digest(message: Message, services: Services) -> None:
    text = await services.teaser.daily_digest()
    if text is None:
        await ui.reply_ui(
            message, "❌ Тизер-канал не настроен или выключен.", db=services.db
        )
        return
    await ui.reply_ui(message, "✅ Дайджест отправлен в тизер-канал.", db=services.db)


@router.message(Command("teaser_test"))
async def teaser_test(message: Message, services: Services) -> None:
    parts = (message.text or "").split()
    kind = parts[1].lower() if len(parts) > 1 else "key"
    if kind not in {"key", "abuse"}:
        await ui.reply_ui(
            message, "Формат: <code>/teaser_test key</code> или <code>abuse</code>", db=services.db
        )
        return
    try:
        await services.teaser.send_test(kind)
    except Exception as exc:  # noqa: BLE001
        await ui.reply_ui(message, f"❌ Не удалось: {exc}", db=services.db)
        return
    await ui.reply_ui(
        message, f"✅ Тестовый тизер ({kind}) отправлен.", db=services.db
    )


@router.message(Command("whoami"))
async def whoami(message: Message, services: Services) -> None:
    await ui.reply_ui(
        message, f"👤 Твой user_id: <code>{message.from_user.id}</code>", db=services.db
    )
