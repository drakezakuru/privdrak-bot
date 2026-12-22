"""Rich Telegram UI: Premium custom emoji (<tg-emoji>, icon_custom_emoji_id) and colored buttons."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Literal

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from . import repo
from .db import Database
from .i18n import t

log = logging.getLogger(__name__)

ButtonStyle = Literal["primary", "success", "danger"]

SETTING_EMOJI_ENABLED = "tg_premium_emoji_enabled"
SETTING_EMOJI_PACK = "tg_premium_emoji_pack"
SETTING_EDIT_MESSAGES = "ui_edit_messages"

_ASSETS_DIR = Path(__file__).resolve().parent / "assets" / "emoji"
_PROTECTED_RE = re.compile(
    r"(<code\b.*?>.*?</code>|<pre\b.*?>.*?</pre>|<tg-emoji\b.*?>.*?</tg-emoji>|<a\b.*?>.*?</a>)",
    re.DOTALL | re.IGNORECASE,
)
_TG_EMOJI_TAG_RE = re.compile(r'<tg-emoji\s+emoji-id="[^"]*">(.*?)</tg-emoji>', re.DOTALL)

_CORE_PACK1: dict[str, str] = {
    "🔥": "5388865324210758946",
    "🎁": "5386399115334692323",
    "🔑": "5386748824456836080",
    "💰": "5388894568643075072",
    "⚡": "5386640204733916033",
    "🏆": "5388840495004821140",
    "📄": "5388672591848316220",
    "🎯": "5388677114448880853",
    "👤": "5386495223817871813",
    "🔗": "5386807661213824683",
    "🛡": "5386580543343207058",
    "💎": "5386393231229494023",
    "👑": "5388567631437537419",
    "💬": "5388914355557413781",
    "⬅️": "5389095431378609430",
    "🔁": "5388591180743221064",
    "❌": "5388743759456412168",
    "❓": "5386464944298436451",
    "❗️": "5388722306094768750",
    "✅": "5386545771287980919",
    "🔓": "5386727160641790708",
    "🔒": "5386562702049059530",
    "🔄": "5388850386314503354",
    "📊": "5388788203777992720",
    "🪙": "5388894568643075072",
    "📅": "5388672591848316220",
    "🚫": "5388743759456412168",
}

_CORE_PACK2: dict[str, str] = {
    "🔥": "5389007320124532805",
    "🎁": "5386727688922769797",
    "🔑": "5389091415584185605",
    "💰": "5388640748960784279",
    "⚡": "5386674491457839535",
    "🏆": "5388861948366464913",
    "📄": "5389070765381428676",
    "🎯": "5388623908394017718",
    "👤": "5389081893641690694",
    "🔗": "5388867630608200274",
    "🛡": "5389019045385248788",
    "💎": "5388663791460329278",
    "👑": "5388847740614649771",
    "💬": "5388698464731309144",
    "⬅️": "5388607806561625176",
    "🔁": "5388850386314503354",
    "❌": "5389030908084922922",
    "❓": "5388774300968856252",
    "❗️": "5388834378971390644",
    "✅": "5388882370935956168",
    "🔓": "5388823508409164314",
    "🔒": "5386621998367549685",
    "🔄": "5388850386314503354",
    "📊": "5388991944141611665",
    "🪙": "5388640748960784279",
    "📅": "5389070765381428676",
    "🚫": "5389030908084922922",
}

EMOJI_ALIASES: dict[str, str] = {
    "🐉": "🔥",
    "👇": "⬇️",
    "💖": "❤️",
    "💗": "❤️",
    "❤": "❤️",
    "🎟": "🎁",
    "🛟": "🛡",
    "💳": "🪙",
    "💸": "💰",
    "💵": "💰",
    "◀": "⬅️",
    "◀️": "⬅️",
    "▶": "▶️",
    "➡": "➡️",
    "⬇": "⬇️",
    "⬆": "⬆️",
    "✖": "❌",
    "⭐": "⭐️",
    "🛠": "🔧",
    "⚙": "⚙️",
    "📋": "📄",
    "🧾": "📄",
    "🎲": "🎯",
    "🎰": "🎯",
    "🧹": "🗑",
    "🚀": "⚡",
    "🔍": "🔎",
    "📡": "🌐",
    "💻": "🖥",
    "📚": "📖",
    "🔐": "🔒",
    "🛒": "📦",
    "🏭": "🏪",
    "⛔": "🚫",
    "⚠": "❗️",
    "⚠️": "❗️",
    "ℹ️": "ℹ",
    "🔴": "⭕️",
    "🟠": "⚪️",
    "🟢": "✅",
    "🔢": "🔣",
    "🥉": "🏆",
    "🥈": "🏆",
    "🏅": "🏆",
    "♻": "♻️",
    "⏳": "⌛️",
    "🕒": "⏰",
    "⏸️": "⏸",
    "🗑️": "🗑",
}


def _load_pack_file(num: str, fallback: dict[str, str]) -> dict[str, str]:
    path = _ASSETS_DIR / f"pack{num}_mapping.json"
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and len(data) >= 16:
                return {
                    str(k): str(v).strip()
                    for k, v in data.items()
                    if str(k) and str(v).strip().isdigit()
                }
    except Exception:  # noqa: BLE001
        log.warning("failed to load emoji pack %s", num)
    return dict(fallback)


PACKS: dict[str, dict[str, str]] = {
    "1": _load_pack_file("1", _CORE_PACK1),
    "2": _load_pack_file("2", _CORE_PACK2),
}


def get_effective_emoji_map(pack: str = "1") -> dict[str, str]:
    base = PACKS.get(str(pack), PACKS["1"])
    effective = dict(base)
    for alias, target in EMOJI_ALIASES.items():
        if alias not in effective and target in effective:
            effective[alias] = effective[target]
    return effective


def apply_premium_emoji(text: str, *, enabled: bool = True, pack: str = "1") -> str:
    """Wrap standard emoji in <tg-emoji emoji-id="...">...</tg-emoji> outside code/pre/a tags."""
    if not text or not enabled:
        return text
    effective = get_effective_emoji_map(pack)
    if not effective:
        return text
    keys = sorted(effective.keys(), key=len, reverse=True)
    parts = _PROTECTED_RE.split(text)
    for idx, part in enumerate(parts):
        if idx % 2 == 1:
            continue
        # Use placeholders so a shorter emoji inside a tag does not get replaced twice.
        placeholders: list[tuple[str, str]] = []
        for i, em in enumerate(keys):
            if em in part:
                token = f"\x00EM{i}\x00"
                tag = f'<tg-emoji emoji-id="{effective[em]}">{em}</tg-emoji>'
                part = part.replace(em, token)
                placeholders.append((token, tag))
        for token, tag in placeholders:
            part = part.replace(token, tag)
        parts[idx] = part
    return "".join(parts)


def strip_premium_emoji(text: str) -> str:
    if not text:
        return text
    return _TG_EMOJI_TAG_RE.sub(r"\1", text)


def btn(
    text: str,
    *,
    callback_data: str | None = None,
    url: str | None = None,
    style: ButtonStyle | None = None,
    enabled: bool = True,
    pack: str = "1",
) -> InlineKeyboardButton:
    """Build an InlineKeyboardButton with optional Bot API 9.4+ style and icon_custom_emoji_id."""
    icon_id: str | None = None
    clean_text = text
    if enabled:
        effective = get_effective_emoji_map(pack)
        for em in sorted(effective.keys(), key=len, reverse=True):
            if text.startswith(em):
                icon_id = effective[em]
                stripped = text[len(em) :].strip()
                clean_text = stripped or text
                break
    return InlineKeyboardButton(
        text=clean_text,
        callback_data=callback_data,
        url=url,
        style=style,
        icon_custom_emoji_id=icon_id,
    )


def apply_keyboard_theme(
    markup: InlineKeyboardMarkup | None, *, enabled: bool = True, pack: str = "1"
) -> InlineKeyboardMarkup | None:
    """Apply icon_custom_emoji_id to any button in markup that starts with a known emoji."""
    if markup is None or not enabled:
        return markup
    effective = get_effective_emoji_map(pack)
    keys = sorted(effective.keys(), key=len, reverse=True)
    new_rows: list[list[InlineKeyboardButton]] = []
    for row in markup.inline_keyboard:
        new_row: list[InlineKeyboardButton] = []
        for button in row:
            if button.icon_custom_emoji_id:
                new_row.append(button)
                continue
            text = button.text or ""
            matched_id: str | None = None
            clean_text = text
            for em in keys:
                if text.startswith(em):
                    matched_id = effective[em]
                    stripped = text[len(em) :].strip()
                    clean_text = stripped or text
                    break
            if matched_id:
                new_row.append(
                    button.model_copy(
                        update={"text": clean_text, "icon_custom_emoji_id": matched_id}
                    )
                )
            else:
                new_row.append(button)
        new_rows.append(new_row)
    return InlineKeyboardMarkup(inline_keyboard=new_rows)


def strip_keyboard_custom_emoji(
    markup: InlineKeyboardMarkup | None, *, styles: bool = False
) -> InlineKeyboardMarkup | None:
    if markup is None:
        return None
    new_rows: list[list[InlineKeyboardButton]] = []
    for row in markup.inline_keyboard:
        new_row: list[InlineKeyboardButton] = []
        for button in row:
            update: dict[str, object] = {"icon_custom_emoji_id": None}
            if styles:
                update["style"] = None
            if button.icon_custom_emoji_id or (styles and button.style):
                new_row.append(button.model_copy(update=update))
            else:
                new_row.append(button)
        new_rows.append(new_row)
    return InlineKeyboardMarkup(inline_keyboard=new_rows)


async def get_ui_prefs(db: Database, *, default_enabled: bool = True, default_pack: str = "1") -> tuple[bool, str]:
    raw_enabled = await repo.get_setting(db, SETTING_EMOJI_ENABLED)
    raw_pack = await repo.get_setting(db, SETTING_EMOJI_PACK)
    enabled = default_enabled if raw_enabled is None else (raw_enabled == "1")
    pack = raw_pack if raw_pack in {"1", "2"} else default_pack
    return enabled, pack


async def set_ui_enabled(db: Database, enabled: bool) -> None:
    await repo.set_setting(db, SETTING_EMOJI_ENABLED, "1" if enabled else "0")


async def set_ui_pack(db: Database, pack: str) -> None:
    if pack not in {"1", "2"}:
        raise ValueError("pack must be '1' or '2'")
    await repo.set_setting(db, SETTING_EMOJI_PACK, pack)


async def get_edit_pref(db: Database) -> bool:
    """Whether callback replies should edit the current message (default: new messages)."""
    raw = await repo.get_setting(db, SETTING_EDIT_MESSAGES)
    return raw == "1"


async def set_edit_pref(db: Database, enabled: bool) -> None:
    await repo.set_setting(db, SETTING_EDIT_MESSAGES, "1" if enabled else "0")


async def _buy_button(
    db: Database | None, lang: str = "ru"
) -> InlineKeyboardButton | None:
    if db is None:
        return None
    username = await repo.get_setting(db, "bot_username")
    if not username:
        return None
    return InlineKeyboardButton(
        text=t(lang, "buy_button"),
        url=f"https://t.me/{username}?start=buy",
        style="success",
    )


def _has_purchase_button(markup: InlineKeyboardMarkup) -> bool:
    purchase_words = (
        "купить",
        "оплат",
        "продлить",
        "крипт",
        "tribute",
        "crypto",
        "lolz",
        "xrocket",
        "stars",
        "⭐",
        "buy",
        "pay",
        "renew",
        "checkout",
        "subscribe",
    )
    purchase_hosts = ("tribute.tg", "pay.crypt.bot", "lzt.market", "xrocket")
    for row in markup.inline_keyboard:
        for button in row:
            text = (button.text or "").lower()
            data = (button.callback_data or "").lower()
            url = (button.url or "").lower()
            if any(word in text for word in purchase_words):
                return True
            if data == "plans" or data.startswith(("plan:", "pay:", "buy:")):
                return True
            if "start=buy" in url or "start=teaser" in url:
                return True
            if any(host in url for host in purchase_hosts):
                return True
    return False


async def ensure_buy_button(
    markup: InlineKeyboardMarkup | None, db: Database | None, lang: str = "ru"
) -> InlineKeyboardMarkup | None:
    """Append a "buy access" link to the markup (opt-in via buy_button=True on send).

    Never appends to admin menus and never duplicates an existing purchase button.
    """
    if markup is not None and any(
        (button.callback_data or "").startswith("admin:")
        for row in markup.inline_keyboard
        for button in row
    ):
        # Admin menus must not get a customer-facing buy button.
        return markup
    button = await _buy_button(db, lang)
    if button is None:
        return markup
    if markup is None:
        return InlineKeyboardMarkup(inline_keyboard=[[button]])
    if _has_purchase_button(markup):
        return markup
    return InlineKeyboardMarkup(
        inline_keyboard=[*markup.inline_keyboard, [button]]
    )


async def render_and_send(
    bot: Bot,
    chat_id: int,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
    *,
    db: Database | None = None,
    buy_button: bool = False,
    lang: str = "ru",
) -> None:
    enabled, pack = (await get_ui_prefs(db)) if db is not None else (True, "1")
    styled_text = apply_premium_emoji(text, enabled=enabled, pack=pack)
    styled_markup = apply_keyboard_theme(reply_markup, enabled=enabled, pack=pack)
    if buy_button:
        styled_markup = await ensure_buy_button(styled_markup, db, lang)
    try:
        await bot.send_message(chat_id, styled_text, reply_markup=styled_markup)
    except TelegramBadRequest as exc:
        err = str(exc).lower()
        if any(
            k in err
            for k in (
                "custom_emoji",
                "document_invalid",
                "parse entities",
                "button_custom_emoji",
                "button_style",
            )
        ):
            await bot.send_message(
                chat_id,
                strip_premium_emoji(styled_text),
                reply_markup=strip_keyboard_custom_emoji(
                    styled_markup, styles="button_style" in err
                ),
            )
        else:
            raise


async def reply_ui(
    target: Message | CallbackQuery,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
    *,
    db: Database | None = None,
    edit: bool = False,
    buy_button: bool = False,
    lang: str = "ru",
) -> None:
    enabled, pack = (await get_ui_prefs(db)) if db is not None else (True, "1")
    styled_text = apply_premium_emoji(text, enabled=enabled, pack=pack)
    styled_markup = apply_keyboard_theme(reply_markup, enabled=enabled, pack=pack)
    if buy_button:
        styled_markup = await ensure_buy_button(styled_markup, db, lang)
    # Editing is a global opt-in preference: by default always send a new message,
    # even if the caller passed edit=True.
    message = target.message if isinstance(target, CallbackQuery) else target
    # A review photo cannot be turned into a text menu with editMessageText.
    edit = edit and not getattr(message, "photo", None) and db is not None and await get_edit_pref(db)
    try:
        if edit and isinstance(target, CallbackQuery):
            await message.edit_text(styled_text, reply_markup=styled_markup)
        else:
            await message.answer(styled_text, reply_markup=styled_markup)
    except TelegramBadRequest as exc:
        err = str(exc).lower()
        if "message is not modified" in err:
            return
        if any(
            k in err
            for k in (
                "custom_emoji",
                "document_invalid",
                "parse entities",
                "button_custom_emoji",
                "button_style",
            )
        ):
            plain_text = strip_premium_emoji(styled_text)
            plain_markup = strip_keyboard_custom_emoji(
                styled_markup, styles="button_style" in err
            )
            if edit and isinstance(target, CallbackQuery):
                await message.edit_text(plain_text, reply_markup=plain_markup)
            else:
                await message.answer(plain_text, reply_markup=plain_markup)
        else:
            raise
