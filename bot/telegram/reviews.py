"""Private review composer, public reader and administrator queue."""

from __future__ import annotations

import logging
import secrets
from datetime import UTC, datetime
from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from .. import repo, reviews, ui
from ..domain import now_ts
from ..i18n import t, user_lang
from ..services.container import Services

log = logging.getLogger(__name__)
router = Router(name="reviews")
router.message.filter(F.chat.type == "private")
router.callback_query.filter(F.message.chat.type == "private")


class ReviewForm(StatesGroup):
    preview = State()
    content = State()


def label(lang: str, ru: str, en: str) -> str:
    return en if lang == "en" else ru


def check_error(lang: str) -> str:
    return label(
        lang,
        "Telegram не подтвердил участие. Попробуй ещё раз чуть позже.",
        "Could not check membership with Telegram. Please try again later.",
    )


def button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data="rv:" + data)


def keyboard(rows: list) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def language(services: Services, user) -> str:
    return user_lang(await repo.get_user(services.db, user.id) or user)


async def card(services: Services, review, lang: str) -> str:
    name = (
        "@" + escape(review["username"])
        if review["username"]
        else label(lang, "Аноним", "Anonymous")
    )
    member_only = review["purchase"] == reviews.MEMBER
    lines = [
        "⭐" * review["rating"] + f"  <b>{name}</b>",
        label(
            lang,
            "✓ Участие в приватке подтверждено на момент отзыва",
            "✓ Verified member at submission",
        )
        if member_only
        else label(lang, "✓ Покупка подтверждена", "✓ Verified purchase"),
    ]
    if member_only:
        if review["checkout"] == "reported_tribute":
            lines.append(
                label(
                    lang,
                    "💳 Оформление: Tribute (со слов автора)",
                    "💳 Via Tribute (self-reported)",
                )
            )
    elif review["checkout"] == "tribute":
        lines.append(label(lang, "💳 Оформление: через Tribute", "💳 Via Tribute"))
    else:
        lines.append(label(lang, "🤖 Оформление: в боте", "🤖 Purchased in the bot"))
    if not member_only and review["show_purchase"]:
        date = datetime.fromtimestamp(review["bought_at"], UTC).strftime("%d.%m.%Y")
        lines.append(
            label(lang, "Покупка: ", "Purchased: ")
            + date
            + " · "
            + t(lang, "plan_days", days=review["days"])
        )
    if not member_only and review["show_status"]:
        active = await repo.access_until(services.db, review["user_id"]) > now_ts()
        lines.append(
            label(lang, "Подписка активна", "Active subscription")
            if active
            else label(lang, "Подписка неактивна", "Inactive subscription")
        )
    if review["body"]:
        lines.append("\n" + escape(review["body"]))
    return "\n".join(lines)


async def themed(services: Services, send, text: str, markup: InlineKeyboardMarkup) -> None:
    enabled, pack = await ui.get_ui_prefs(services.db)
    if enabled:
        try:
            await send(
                ui.apply_premium_emoji(text, pack=pack), ui.apply_keyboard_theme(markup, pack=pack)
            )
            return
        except TelegramBadRequest:
            # Retry the original markup too: custom button icons can be rejected separately.
            log.info("Retrying review without custom emoji")
    await send(text, markup)


async def display(
    services: Services, message: Message, text: str, rows: list, photo: str | None = None
) -> None:
    markup = keyboard(rows)
    if photo:

        async def send_photo(caption, buttons):
            await message.answer_photo(photo, caption=caption, reply_markup=buttons)

        try:
            await themed(services, send_photo, text, markup)
            return
        except TelegramBadRequest:
            log.warning("Could not display review photo")
            # Never approve or submit media that could not be inspected.
            safe = []
            for row in rows:
                buttons = [
                    b
                    for b in row
                    if not (b.callback_data or "").startswith("rv:approve:")
                    and not (b.callback_data or "").endswith(":send")
                ]
                if buttons:
                    safe.append(buttons)
            markup = keyboard(safe)
            text += "\n📷 ⚠️ Фото недоступно / Photo unavailable"

    async def send_text(body, buttons):
        await message.answer(body, reply_markup=buttons, disable_web_page_preview=True)

    await themed(services, send_text, text, markup)


async def browse(
    message: Message,
    services: Services,
    uid: int,
    lang: str,
    offset: int = 0,
    *,
    pending: bool = False,
) -> None:
    admin = uid in services.config.admin_ids
    if pending and not admin:
        return
    db = services.db
    item = await reviews.page(db, offset, pending=pending)
    if offset and not item:
        offset = 0
        item = await reviews.page(db, offset, pending=pending)
    title = "💬 Заявки на отзывы" if pending else t(lang, "menu_reviews")
    rows = []
    photo = None
    if item:
        total = item["total"]
        prefix = "queue" if pending else "list"
        if not pending:
            title += f" · {item['average']:.1f}/5"
        text = f"<b>{title}</b>  ·  {offset + 1}/{total}\n\n" + await card(services, item, lang)
        photo = item["photo"]
        if total > 1:
            rows.append(
                [
                    button("‹", f"{prefix}:{(offset - 1) % total}"),
                    button("›", f"{prefix}:{(offset + 1) % total}"),
                ]
            )
        if pending:
            rows.append(
                [
                    button("✅ Одобрить", f"approve:{item['id']}"),
                    button("❌ Отклонить", f"reject:{item['id']}"),
                ]
            )
        elif admin:
            rows.append([button("Снять с публикации", f"hide:{item['id']}")])
    else:
        text = f"<b>{title}</b>\n\n" + (
            "Нет новых заявок."
            if pending
            else label(
                lang,
                "Пока нет отзывов. Оценку могут оставить участники приватки и покупатели подписки.",
                "No reviews yet. Channel members and verified buyers can leave a rating.",
            )
        )
    if pending:
        rows.append([InlineKeyboardButton(text="⬅️ Админка", callback_data="admin:stats")])
    else:
        own = await reviews.mine(db, uid)
        if own:
            if not own["verified"]:
                text += label(
                    lang,
                    "\n\nТвой отзыв скрыт: покупка больше не подтверждена.",
                    "\n\nYour review is hidden: purchase no longer verified.",
                )
            elif own["status"] == "pending":
                text += label(lang, "\n\nТвой отзыв на проверке.", "\n\nYour review is pending.")
            rows.append(
                [
                    button(
                        label(lang, "Убрать мой отзыв", "Remove my review"), f"withdraw:{own['id']}"
                    )
                ]
            )
        else:
            # Check Telegram on intent, not every time a reader turns a page.
            rows.append([button(label(lang, "✍️ Оставить отзыв", "✍️ Write a review"), "new:0")])
            if not await reviews.latest_purchase(db, uid):
                rows.append([InlineKeyboardButton(text=t(lang, "menu_buy"), callback_data="plans")])
        rows.append(
            [
                InlineKeyboardButton(
                    text=label(lang, "⬅️ В меню", "⬅️ Main menu"), callback_data="menu"
                )
            ]
        )
    await display(services, message, text, rows, photo)


async def preview(
    message: Message, state: FSMContext, services: Services, lang: str, draft: dict
) -> None:
    # Every change invalidates the previous preview's submit button.
    nonce = secrets.token_hex(5)
    await state.set_state(ReviewForm.preview)
    await state.set_data({"nonce": nonce, "draft": draft})

    def action(caption: str, key: str) -> InlineKeyboardButton:
        return button(caption, f"edit:{nonce}:{key}")

    text = label(
        lang,
        "<b>Предпросмотр</b> · так увидят отзыв\n\n",
        "<b>Preview</b> · what readers will see\n\n",
    ) + await card(services, draft, lang)
    text += label(
        lang,
        "\n\nПосле проверки отзыв увидят все пользователи бота. Проверь текст и фото на личные данные.",
        "\n\nOnce approved, this is visible to all bot users. Check your text and photo for personal details.",
    )
    if draft["show_status"]:
        text += label(lang, " Статус обновляется.", " Status updates live.")
    rows = [[action(("✓ " if draft["rating"] == i else "") + str(i), str(i)) for i in range(1, 6)]]
    for key, ru, en in [
        ("username", "Показать @ник", "Show @username"),
        ("show_purchase", "Дата покупки и срок", "Purchase date and term"),
        ("show_status", "Статус подписки", "Subscription status"),
    ]:
        if draft["purchase"] == reviews.MEMBER and key != "username":
            continue
        rows.append([action(("☑ " if draft[key] else "☐ ") + label(lang, ru, en), key)])
    if draft["purchase"] == reviews.MEMBER:
        checked = "☑ " if draft["checkout"] == "reported_tribute" else "☐ "
        rows.append(
            [action(checked + label(lang, "Оформлял через Tribute", "I used Tribute"), "tribute")]
        )
    rows.append([action(label(lang, "📷 Текст или фото", "📷 Text or photo"), "content")])
    clear = []
    if draft["body"]:
        clear.append(action(label(lang, "Убрать текст", "Clear text"), "cleartext"))
    if draft["photo"]:
        clear.append(action(label(lang, "Убрать фото", "Clear photo"), "clearphoto"))
    if clear:
        rows.append(clear)
    rows += [
        [action(label(lang, "📨 На проверку", "📨 Submit for review"), "send")],
        [button(label(lang, "Отмена", "Cancel"), "list:0")],
    ]
    await display(services, message, text, rows, draft["photo"])


async def notify(services: Services, uid: int, text: str, target: str) -> None:
    async def send(body, buttons):
        await services.bot.send_message(uid, body, reply_markup=buttons)

    try:
        await themed(
            services,
            send,
            text,
            keyboard(
                [[button("💬 Отзывы" if target == "queue:0" else "💬 Reviews / Отзывы", target)]]
            ),
        )
    except TelegramAPIError:
        log.warning("Review notification unavailable; decision retained")


@router.message(Command("reviews"))
async def open_reviews(message: Message, state: FSMContext, services: Services) -> None:
    await state.clear()
    await browse(
        message, services, message.from_user.id, await language(services, message.from_user)
    )


@router.callback_query(
    F.data.regexp(r"^rv:(list|queue|new|rate|approve|reject|hide|withdraw|confirm):[0-9]{1,16}$")
)
async def navigate(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    _, action, value = callback.data.split(":")
    n = int(value)
    user, message, db = callback.from_user, callback.message, services.db
    uid = user.id
    lang = await language(services, user)
    admin_action = action in {"queue", "approve", "reject", "hide"}
    if admin_action and uid not in services.config.admin_ids:
        return await callback.answer("⛔", show_alert=True)
    await state.clear()
    if action in {"list", "queue"}:
        await callback.answer()
        return await browse(message, services, uid, lang, n, pending=action == "queue")
    if action in {"new", "rate"}:
        if await reviews.mine(db, uid):
            return await callback.answer(
                label(lang, "У тебя уже есть отзыв.", "You already have a review."), show_alert=True
            )
        receipt = await reviews.latest_purchase(db, uid)
        if not receipt:
            try:
                joined = await services.access.is_in_chat(uid)
            except (TelegramAPIError, TimeoutError):
                return await callback.answer(check_error(lang), show_alert=True)
            if not joined:
                return await callback.answer(
                    label(
                        lang,
                        "Чтобы оставить отзыв, нужно состоять в приватке или иметь подтверждённую покупку.",
                        "Join the private channel or verify a purchase to leave a review.",
                    ),
                    show_alert=True,
                )
            # A Tribute subscriber may open /reviews without ever using /start.
            if await repo.get_user(db, uid) is None:
                await repo.upsert_user(db, uid, None, None, user.language_code)
            receipt = {"user_id": uid, "purchase": reviews.MEMBER, "checkout": "unknown"}
        await callback.answer()
        if action == "new" or n not in range(1, 6):
            await display(
                services,
                message,
                label(
                    lang,
                    "<b>Как тебе приватка?</b>\nПоставь от 1 до 5 звёзд. Текст и фото — по желанию.",
                    "<b>How was your subscription?</b>\nRate 1 to 5 stars. Text and photo are optional.",
                ),
                [
                    [button(f"{i} ⭐", f"rate:{i}") for i in range(1, 6)],
                    [button(t(lang, "back"), "list:0")],
                ],
            )
            return
        draft = dict(
            receipt,
            username=None,
            show_purchase=False,
            show_status=False,
            rating=n,
            body="",
            photo=None,
        )
        return await preview(message, state, services, lang, draft)
    if action == "withdraw":
        await callback.answer()
        return await display(
            services,
            message,
            label(
                lang,
                "Убрать отзыв из бота? Уже отправленные сообщения останутся.",
                "Remove your review from the bot? Previously sent messages will remain.",
            ),
            [
                [
                    button(label(lang, "Да, убрать", "Yes, remove"), f"confirm:{n}"),
                    button(t(lang, "back"), "list:0"),
                ]
            ],
        )
    if action == "confirm":
        changed = await reviews.remove(db, n, owner=uid)
    elif action == "approve":
        changed = await reviews.approve(db, n)
    else:
        changed = await reviews.remove(db, n, status="approved" if action == "hide" else "pending")
    if not changed:
        return await callback.answer(
            label(
                lang,
                "Отзыв недоступен или уже обработан.",
                "Review unavailable or already processed.",
            ),
            show_alert=True,
        )
    await callback.answer("✅")
    if admin_action:
        owner = changed["user_id"]
        lang_owner = user_lang(await repo.get_user(db, owner))
        texts = {
            "approve": ("✅ Твой отзыв опубликован.", "✅ Your review is live."),
            "reject": (
                "Отзыв не прошёл проверку. Можно отправить новый.",
                "Your review was declined. You can submit a new one.",
            ),
            "hide": ("Отзыв снят с публикации.", "Your review was unpublished."),
        }
        await notify(services, owner, label(lang_owner, *texts[action]), "list:0")
    await browse(message, services, uid, lang, pending=action in {"approve", "reject"})


@router.callback_query(F.data.startswith("rv:edit:"))
async def edit(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    lang = await language(services, callback.from_user)
    data = await state.get_data()
    _, _, nonce, action = callback.data.split(":", 3)
    if data.get("nonce") != nonce or not data.get("draft"):
        return await callback.answer(
            label(lang, "Открой последний предпросмотр.", "Use the latest preview."),
            show_alert=True,
        )
    draft = data["draft"].copy()
    if action == "send" and await state.get_state() == ReviewForm.preview.state:
        uid = callback.from_user.id
        if draft["username"] and draft["username"] != callback.from_user.username:
            draft["username"] = None
            await callback.answer()
            return await preview(callback.message, state, services, lang, draft)
        try:
            result = await reviews.submit(
                services.db, uid, draft, check_member=services.access.is_in_chat
            )
        except (TelegramAPIError, TimeoutError):
            return await callback.answer(check_error(lang), show_alert=True)
        if not result:
            return await callback.answer(
                label(
                    lang,
                    "Проверь участие в приватке или покупку. Можно оставить один отзыв, между заявками нужна минута.",
                    "Check your membership or purchase. One review per person, one minute between submissions.",
                ),
                show_alert=True,
            )
        await state.clear()
        await callback.answer(
            label(lang, "Отзыв отправлен на проверку.", "Submitted for review."), show_alert=True
        )
        for admin in services.config.admin_ids:
            await notify(services, admin, "💬 Новый отзыв ожидает проверки.", "queue:0")
        return await browse(callback.message, services, uid, lang)
    if action == "content":
        await state.set_state(ReviewForm.content)
        await callback.answer()
        return await display(
            services,
            callback.message,
            label(
                lang,
                f"Пришли текст до {reviews.MAX_BODY} символов или одно фото с подписью или без. Убери личные данные со скриншота.",
                f"Send up to {reviews.MAX_BODY} characters or one photo with an optional caption. Remove personal details.",
            ),
            [[button(t(lang, "back"), f"edit:{nonce}:back")]],
        )
    if action == "username":
        if not callback.from_user.username and not draft["username"]:
            return await callback.answer(
                label(lang, "В Telegram не задан @ник.", "No Telegram username set."),
                show_alert=True,
            )
        draft["username"] = None if draft["username"] else callback.from_user.username
    elif action == "tribute" and draft["purchase"] == reviews.MEMBER:
        draft["checkout"] = (
            "unknown" if draft["checkout"] == "reported_tribute" else "reported_tribute"
        )
    elif action in {"show_status", "show_purchase"} and draft["purchase"] != reviews.MEMBER:
        draft[action] = not draft[action]
    elif action in {"1", "2", "3", "4", "5"}:
        draft["rating"] = int(action)
    elif action == "cleartext":
        draft["body"] = ""
    elif action == "clearphoto":
        draft["photo"] = None
    await callback.answer()
    await preview(callback.message, state, services, lang, draft)


@router.message(ReviewForm.content, (F.text & ~F.text.startswith("/")) | F.photo)
async def content(message: Message, state: FSMContext, services: Services) -> None:
    lang = await language(services, message.from_user)
    body = (message.text or message.caption or "").strip()
    if message.media_group_id or len(body) > reviews.MAX_BODY or not (body or message.photo):
        return await message.answer(
            label(
                lang,
                f"Пришли одно фото или текст до {reviews.MAX_BODY} символов.",
                f"Send one photo or up to {reviews.MAX_BODY} characters.",
            )
        )
    draft = (await state.get_data())["draft"].copy()
    if body:
        draft["body"] = body
    if message.photo:
        draft["photo"] = message.photo[-1].file_id
    await preview(message, state, services, lang, draft)
