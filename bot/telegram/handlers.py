"""User-facing handlers: colored menus, premium emoji, plans, checkout, /my, /cancel, /resume."""

from __future__ import annotations

import html
import json
import logging
from urllib.parse import quote

from aiogram import F, Router
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    PreCheckoutQuery,
)

from .. import repo, ui
from ..domain import format_money, format_until, now_ts
from ..i18n import plan_title, t, user_lang
from ..services.container import Services
from ..services.notify import notify_admins
from ..services.payments import CheckoutError

log = logging.getLogger(__name__)
router = Router(name="user")
# Subscription commands are private-chat only; group messages are handled by
# the membership/teaser router and must not trigger /start, /my, etc.
router.message.filter(F.chat.type == "private")


class PromoStates(StatesGroup):
    waiting = State()

PROVIDER_ICONS = {
    "tribute": "💳",
    "tribute_link": "💳",
    "cryptobot": "🤖",
    "lolz": "🔥",
    "xrocket": "🚀",
    "stars": "⭐",
}


def main_menu(
    *,
    is_admin: bool = False,
    has_access: bool = False,
    key_offer: bool = False,
    lang: str = "ru",
) -> InlineKeyboardMarkup:
    buy_label = t(lang, "menu_buy_renew") if has_access else t(lang, "menu_buy")
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=buy_label,
                callback_data="plans",
                style="success",
            )
        ],
    ]
    if key_offer:
        rows.append(
            [
                InlineKeyboardButton(
                    text=t(lang, "menu_key"),
                    callback_data="key:offer",
                    style="primary",
                )
            ]
        )
    rows.extend(
        [
            [
                InlineKeyboardButton(
                    text=t(lang, "menu_my"),
                    callback_data="my",
                    style="primary",
                ),
                InlineKeyboardButton(
                    text=t(lang, "menu_ref"),
                    callback_data="ref",
                    style="primary",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=t(lang, "menu_promo"),
                    callback_data="promo:enter",
                ),
                InlineKeyboardButton(
                    text=t(lang, "menu_docs"),
                    callback_data="docs",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=t(lang, "menu_reviews"), callback_data="rv:list:0"
                ),
                InlineKeyboardButton(
                    text=t(lang, "menu_help"),
                    callback_data="help",
                )
            ],
            [
                InlineKeyboardButton(
                    text=t(lang, "menu_lang"),
                    callback_data="lang:menu",
                )
            ],
        ]
    )
    if is_admin:
        rows.append(
            [
                InlineKeyboardButton(
                    text=t(lang, "menu_admin"),
                    callback_data="admin:stats",
                    style="danger",
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def plans_keyboard(
    plans, lang: str = "ru", prices: dict[int, int] | None = None
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    per_day = [
        (int(plan["price"]) / max(1, int(plan["days"]))) for plan in plans
    ]
    best_idx = min(range(len(plans)), key=lambda i: per_day[i]) if plans else -1
    middle_idx = len(plans) // 2 if len(plans) >= 3 else -1
    for idx, plan in enumerate(plans):
        badge = ""
        if idx == best_idx and len(plans) > 1:
            badge = f" · {t(lang, 'badge_best')}"
        elif idx == middle_idx:
            badge = f" · {t(lang, 'badge_optimal')}"
        stars = f" · {int(plan['stars_amount'])} ⭐️" if plan["stars_amount"] else ""
        style = "success" if idx == best_idx else "primary"
        base_price = int(plan["price"])
        currency = str(plan["currency"])
        price_text = format_money(base_price, currency)
        if prices is not None:
            discounted = prices.get(int(plan["id"]))
            if discounted is not None and discounted < base_price:
                price_text = format_money(discounted, currency)
        rows.append(
            [
                InlineKeyboardButton(
                    text=(
                        f"💎 {plan_title(plan, lang)} — "
                        f"{price_text} "
                        f"/ {t(lang, 'plan_days', days=int(plan['days']))}{stars}{badge}"
                    ),
                    callback_data=f"plan:{plan['id']}",
                    style=style,
                )
            ]
        )
    rows.append(
        [InlineKeyboardButton(text=t(lang, "back"), callback_data="menu")]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def plans_price_text(
    plans, lang: str = "ru", prices: dict[int, int] | None = None
) -> str:
    """Price lines with the old price struck out when a discount applies."""
    lines: list[str] = []
    for plan in plans:
        base_price = int(plan["price"])
        currency = str(plan["currency"])
        discounted = None
        if prices is not None:
            candidate = prices.get(int(plan["id"]))
            if candidate is not None and candidate < base_price:
                discounted = candidate
        if discounted is None:
            lines.append(
                f"• {plan_title(plan, lang)} — {format_money(base_price, currency)}"
            )
        else:
            lines.append(
                f"• {plan_title(plan, lang)} — "
                f"<s>{format_money(base_price, currency)}</s> "
                f"{format_money(discounted, currency)}"
            )
    return "\n".join(lines)


async def _lang_for(services: Services, user) -> str:
    row = await repo.get_user(services.db, user.id)
    return user_lang(row) if row is not None else user_lang(user)


async def _menu_for_user(
    services: Services, user_id: int, lang: str = "ru"
) -> InlineKeyboardMarkup:
    access_until = await repo.access_until(services.db, user_id)
    return main_menu(
        is_admin=user_id in services.config.admin_ids,
        has_access=access_until > now_ts(),
        key_offer=(
            bool(getattr(services.config, "key_offer_enabled", False))
            and await repo.count_key_offers(services.db) > 0
        ),
        lang=lang,
    )


async def _discounted_prices(
    services: Services, user_id: int, plans
) -> dict[int, int]:
    """Effective per-plan prices with the user's active promo applied."""
    prices: dict[int, int] = {}
    for plan in plans:
        try:
            price, _, _ = await services.payments.effective_price(user_id, plan)
        except Exception:  # noqa: BLE001 - a broken promo must not hide the plans
            log.exception("effective_price failed for %s", plan["id"])
            price = int(plan["price"])
        prices[int(plan["id"])] = price
    return prices


async def _apply_promo_link(
    services: Services, user_id: int, code: str, lang: str
) -> tuple[str, bool]:
    """Apply a promo from a ?start=promo_CODE deep link.

    Returns (notice text, should_show_plans).
    """
    code = code.strip().upper()
    promo = await repo.get_promo(services.db, code)
    if (
        promo is None
        or not promo["active"]
        or (promo["expires_at"] and int(promo["expires_at"]) < now_ts())
    ):
        return t(lang, "promo_link_invalid", code=code), False

    if promo["kind"] == "days":
        ok, reason, days = await repo.redeem_gift_promo(
            services.db, code=code, user_id=user_id
        )
        if not ok:
            reason_key = {
                "expired": "promo_expired",
                "used_up": "promo_limit",
                "already_used": "promo_used",
            }.get(reason, "promo_unavailable")
            return (
                t(lang, "promo_link_failed", reason=t(lang, reason_key)),
                False,
            )
        await repo.create_manual_entitlement(
            services.db, user_id=user_id, days=days, admin_id=0
        )
        return t(lang, "promo_link_days", code=code, days=days), False

    if promo["kind"] not in {"discount", "fixed"}:
        return t(lang, "promo_link_invalid", code=code), False
    ok = await repo.set_user_promo(services.db, user_id=user_id, code=code)
    if not ok:
        return (
            t(lang, "promo_link_failed", reason=t(lang, "promo_unavailable")),
            False,
        )
    if promo["kind"] == "fixed":
        discount = f"${int(promo['value']) / 100:.2f}"
    else:
        discount = f"{int(promo['value'])}%"
    return (
        t(lang, "promo_link_applied", code=code, discount=discount),
        True,
    )


def _doc_url(cfg, lang: str, kind: str) -> str:
    """Localized legal document URL (`terms` or `privacy`); English falls back to RU."""
    base = getattr(cfg, f"{kind}_url", "") or ""
    if lang == "en":
        return getattr(cfg, f"{kind}_url_en", "") or base
    return base


def _purchase_notice(services: Services, lang: str) -> str:
    """Nonblocking legal information; only payment accepts the selected order's terms."""
    cfg = services.config
    terms = _doc_url(cfg, lang, "terms")
    privacy = _doc_url(cfg, lang, "privacy")
    terms_label = t(lang, "legal_terms")
    privacy_label = t(lang, "legal_privacy")
    if terms:
        terms_label = f'<a href="{html.escape(terms, quote=True)}">{terms_label}</a>'
    if privacy:
        privacy_label = f'<a href="{html.escape(privacy, quote=True)}">{privacy_label}</a>'
    return t(lang, "purchase_notice", terms=terms_label, privacy=privacy_label)


async def _start_flow(
    target, services: Services, user, payload: str, *, edit: bool = False
) -> None:
    """The /start screen: promo deep links, status and the main menu."""
    lang = await _lang_for(services, user)

    promo_notice = ""
    promo_show_plans = False
    promo_code = ""
    if payload.startswith("promo_"):
        promo_code = payload[len("promo_") :]
    elif (
        payload
        and payload not in {"buy", "teaser"}
        and not payload.startswith("ref")
        and await repo.get_promo(services.db, payload.upper()) is not None
    ):
        # Also accept a bare ?start=CODE link.
        promo_code = payload
    if promo_code:
        promo_notice, promo_show_plans = await _apply_promo_link(
            services, user.id, promo_code, lang
        )

    access_until = await repo.access_until(services.db, user.id)
    if access_until > now_ts():
        status = t(lang, "status_active", until=format_until(access_until))
    else:
        status = t(lang, "status_none")

    if promo_show_plans:
        plans = await repo.list_plans(services.db)
        if plans:
            prices = await _discounted_prices(services, user.id, plans)
            await ui.reply_ui(
                target,
                promo_notice
                + "\n\n"
                + t(lang, "plans_title")
                + "\n\n"
                + plans_price_text(plans, lang, prices)
                + "\n\n"
                + t(lang, "plans_help_start"),
                plans_keyboard(plans, lang, prices),
                db=services.db,
                edit=edit,
            )
            return

    if payload in {"buy", "teaser"}:
        plans = await repo.list_plans(services.db)
        if plans:
            prices = await _discounted_prices(services, user.id, plans)
            await ui.reply_ui(
                target,
                t(lang, "plans_title")
                + "\n\n"
                + plans_price_text(plans, lang, prices)
                + "\n\n"
                + t(lang, "plans_help_start"),
                plans_keyboard(plans, lang, prices),
                db=services.db,
                edit=edit,
            )
            return

    text = (
        (promo_notice + "\n\n" if promo_notice else "")
        + t(lang, "welcome_title")
        + "\n\n"
        + t(lang, "welcome_body")
        + status
        + "\n\n"
        + _purchase_notice(services, lang)
    )
    await ui.reply_ui(
        target,
        text,
        await _menu_for_user(services, user.id, lang),
        db=services.db,
        edit=edit,
    )


@router.message(CommandStart())
async def start(message: Message, state: FSMContext, services: Services) -> None:
    await state.clear()
    user = message.from_user
    if user is None:
        return
    await repo.upsert_user(
        services.db, user.id, user.username, user.first_name, user.language_code
    )

    parts = (message.text or "").split(maxsplit=1)
    payload = parts[1] if len(parts) == 2 else ""
    if payload.startswith("ref"):
        try:
            referrer_id = int(payload[3:])
        except ValueError:
            referrer_id = 0
        if referrer_id and referrer_id != user.id:
            await repo.attach_referral(
                services.db, referrer_id=referrer_id, referred_id=user.id
            )

    if payload.startswith("paid_"):
        order_id_raw = payload[len("paid_"):]
        lang = await _lang_for(services, user)
        if order_id_raw.isdigit():
            order = await repo.get_order_by_id(services.db, int(order_id_raw))
            if order is not None and int(order["user_id"]) == user.id:
                if str(order["status"]) != "paid":
                    try:
                        await services.payments.reconcile_pending_orders()
                    except Exception:  # noqa: BLE001 - non-fatal, webhook may still arrive
                        log.exception("pending order reconcile on return failed")
                    order = await repo.get_order_by_id(services.db, int(order_id_raw))
                if order is not None and str(order["status"]) == "paid":
                    await ui.reply_ui(
                        message,
                        t(lang, "xrocket_paid_ok"),
                        await _menu_for_user(services, user.id, lang),
                        db=services.db,
                    )
                    return
                await ui.reply_ui(
                    message,
                    t(lang, "xrocket_paid_wait"),
                    await _menu_for_user(services, user.id, lang),
                    db=services.db,
                )
                return
        await _start_flow(message, services, user, "")
        return

    await _start_flow(message, services, user, payload)


@router.callback_query(F.data.startswith("terms:accept"))
@router.callback_query(F.data.startswith("terms:decline"))
async def terms_accept(callback: CallbackQuery, services: Services) -> None:
    """Old terms buttons are navigation only, never evidence of acceptance."""
    parts = (callback.data or "").split(":", 2)
    payload = parts[2] if len(parts) == 3 else ""
    user = callback.from_user
    await repo.upsert_user(
        services.db, user.id, user.username, user.first_name, user.language_code
    )
    await callback.answer()
    await _start_flow(callback, services, user, payload, edit=True)


async def terms_decline(callback: CallbackQuery, services: Services) -> None:
    """Compatibility entry point for callers of the old decline handler."""
    await terms_accept(callback, services)


@router.callback_query(F.data == "menu")
async def back_to_menu(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    await state.clear()
    user_id = callback.from_user.id
    lang = await _lang_for(services, callback.from_user)
    access_until = await repo.access_until(services.db, user_id)
    status = (
        t(lang, "status_active", until=format_until(access_until))
        if access_until > now_ts()
        else ""
    )
    await ui.reply_ui(
        callback,
        t(lang, "welcome_title") + status + "\n\n" + t(lang, "menu_action"),
        await _menu_for_user(services, user_id, lang),
        db=services.db,
        edit=True,
    )
    await callback.answer()


def _language_keyboard(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=t(lang, "lang_ru"), callback_data="lang:set:ru"),
                InlineKeyboardButton(text=t(lang, "lang_en"), callback_data="lang:set:en"),
            ],
            [InlineKeyboardButton(text=t(lang, "back"), callback_data="menu")],
        ]
    )


@router.callback_query(F.data == "lang:menu")
async def language_menu(callback: CallbackQuery, services: Services) -> None:
    lang = await _lang_for(services, callback.from_user)
    await ui.reply_ui(
        callback,
        t(lang, "lang_title"),
        _language_keyboard(lang),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("lang:set:"))
async def language_set(callback: CallbackQuery, services: Services) -> None:
    value = (callback.data or "").split(":")[-1]
    if value not in {"ru", "en"}:
        await callback.answer("Unknown language", show_alert=True)
        return
    await repo.upsert_user(
        services.db,
        callback.from_user.id,
        callback.from_user.username,
        callback.from_user.first_name,
        callback.from_user.language_code,
    )
    await repo.set_user_lang(services.db, callback.from_user.id, value)
    await ui.reply_ui(
        callback,
        t(value, "lang_saved") + "\n\n" + t(value, "menu_action"),
        await _menu_for_user(services, callback.from_user.id, value),
        db=services.db,
        edit=True,
    )
    await callback.answer(t(value, "lang_saved"))


@router.message(Command("lang"))
async def language_command(message: Message, services: Services) -> None:
    lang = await _lang_for(services, message.from_user)
    await ui.reply_ui(
        message,
        t(lang, "lang_title"),
        _language_keyboard(lang),
        db=services.db,
    )


def _key_price(offer) -> str:
    price = str(offer["price"])
    currency = str(offer["currency"] or "USD").upper()
    return f"${price}" if currency == "USD" else f"{price} {currency}"


def _offer_field(offer, name: str) -> str:
    try:
        return str(offer[name] or "")
    except (KeyError, IndexError, TypeError):
        return ""


def _offer_title(offer, lang: str) -> str:
    if lang == "en":
        english = _offer_field(offer, "title_en").strip()
        if english:
            return english
    return _offer_field(offer, "title")


def _offer_description(offer, lang: str) -> str:
    if lang == "en":
        english = _offer_field(offer, "description_en").strip()
        if english:
            return english
    return _offer_field(offer, "description")


async def _send_key_card(
    callback: CallbackQuery, services: Services, offer, *, back: str
) -> None:
    cfg = services.config
    lang = await _lang_for(services, callback.from_user)
    title = html.escape(_offer_title(offer, lang))
    desc = html.escape(_offer_description(offer, lang))
    price = html.escape(_key_price(offer))
    payments = html.escape(
        str(
            offer["payments"]
            or getattr(cfg, "key_offer_payments", "")
        )
    )
    support = getattr(cfg, "support_url", "https://t.me/your_support")
    text = f"🔑 <b>{title}</b>\n\n"
    if desc:
        text += f"{desc}\n\n"
    text += t(lang, "key_price", price=price) + "\n"
    if payments:
        text += t(lang, "key_payments", payments=payments) + "\n"

    rows: list[list[InlineKeyboardButton]] = []
    has_secret = bool(str(offer["secret"] or "").strip())
    if has_secret and services.payments is not None:
        plan = await services.payments.key_plan(offer)
        if plan is not None:
            providers = await services.payments.available_for_user(
                callback.from_user.id, plan
            )
            for provider in providers:
                if provider == "tribute_link":
                    continue
                rows.append(
                    [
                        InlineKeyboardButton(
                            text=(
                                f"{PROVIDER_ICONS.get(provider, '💳')} "
                                f"{services.payments.provider_title(provider, lang)}"
                            ),
                            callback_data=f"key:pay:{offer['id']}:{provider}",
                            style="success",
                        )
                    ]
                )
            rows.append(
                [
                    InlineKeyboardButton(
                        text=t(lang, "crypto_title_plain"),
                        callback_data=f"manual:pay:{int(plan['id'])}",
                        style="primary",
                    )
                ]
            )
            text += "\n" + t(lang, "key_auto_note")
    if not rows:
        text += "\n" + t(lang, "key_manual_note")
        text += "\n\n" + _purchase_notice(services, lang)
        rows.append(
            [
                InlineKeyboardButton(
                    text=t(lang, "key_manual_pay"),
                    url=support,
                    style="success",
                )
            ]
        )
    rows.append([InlineKeyboardButton(text=t(lang, "back"), callback_data=back)])
    await ui.reply_ui(
        callback,
        text,
        InlineKeyboardMarkup(inline_keyboard=rows),
        db=services.db,
        edit=True,
    )


@router.callback_query(F.data.startswith("key:pay:"))
async def key_pay(callback: CallbackQuery, services: Services) -> None:
    lang = await _lang_for(services, callback.from_user)
    parts = (callback.data or "").split(":")
    if len(parts) != 4 or not parts[2].isdigit():
        await callback.answer(t(lang, "key_bad"), show_alert=True)
        return
    offer_id, provider = int(parts[2]), parts[3]
    offer = await repo.get_key_offer(services.db, offer_id)
    if (
        offer is None
        or not offer["active"]
        or not str(offer["secret"] or "").strip()
        or services.payments is None
    ):
        await callback.answer(t(lang, "key_unavailable"), show_alert=True)
        return
    plan = await services.payments.key_plan(offer)
    if plan is None:
        await callback.answer(t(lang, "key_unavailable"), show_alert=True)
        return
    if provider not in services.payments.available_for_plan(plan):
        await callback.answer(t(lang, "pay_bad_method"), show_alert=True)
        return
    await checkout(callback, services, plan, provider)


@router.callback_query(F.data == "key:offer")
async def key_offer(callback: CallbackQuery, services: Services) -> None:
    lang = await _lang_for(services, callback.from_user)
    offers = await repo.list_key_offers(services.db)
    if not offers:
        await ui.reply_ui(
            callback,
            t(lang, "key_none"),
            InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text=t(lang, "back"), callback_data="menu")]
                ]
            ),
            db=services.db,
            edit=True,
        )
        await callback.answer()
        return
    if len(offers) == 1:
        await _send_key_card(callback, services, offers[0], back="menu")
        await callback.answer()
        return
    rows = [
        [
            InlineKeyboardButton(
                text=f"🔑 {_offer_title(offer, lang)[:32]} — {_key_price(offer)}",
                callback_data=f"key:view:{offer['id']}",
                style="primary",
            )
        ]
        for offer in offers
    ]
    rows.append([InlineKeyboardButton(text=t(lang, "back"), callback_data="menu")])
    await ui.reply_ui(
        callback,
        t(lang, "key_list"),
        InlineKeyboardMarkup(inline_keyboard=rows),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("key:view:"))
async def key_view(callback: CallbackQuery, services: Services) -> None:
    lang = await _lang_for(services, callback.from_user)
    try:
        offer_id = int(callback.data.split(":", 2)[2])
    except (IndexError, ValueError):
        await callback.answer(t(lang, "key_bad"), show_alert=True)
        return
    offer = await repo.get_key_offer(services.db, offer_id)
    if offer is None or not offer["active"]:
        await callback.answer(t(lang, "key_unavailable"), show_alert=True)
        return
    offers = await repo.list_key_offers(services.db)
    back = "key:offer" if len(offers) > 1 else "menu"
    await _send_key_card(callback, services, offer, back=back)
    await callback.answer()


def _crypto_wallets(services: Services) -> dict[str, str]:
    raw = getattr(services.config, "manual_crypto_wallets", "")
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        log.warning("MANUAL_CRYPTO_WALLETS is not valid JSON")
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        str(label): str(address)
        for label, address in data.items()
        if label and address
    }


async def _crypto_amount(
    services: Services, plan, label: str, lang: str, user_id: int
) -> str:
    if plan is None:
        return "—"
    price_minor = int(plan["price"])
    payments = getattr(services, "payments", None)
    if payments is not None:
        try:
            price_minor, _, _ = await payments.effective_price(user_id, plan)
        except Exception:  # noqa: BLE001 - keep the base price if promo lookup fails
            log.exception("promo price lookup failed")
    if services.crypto is not None:
        return await services.crypto.quote(
            user_id, plan, label, lang, price_minor=price_minor
        )
    rub = format_money(price_minor, str(plan["currency"]))
    asset = label.split()[0].upper()
    rate = getattr(services.config, "cryptopay_rub_per_usdt", None)
    if asset == "USDT" and rate:
        base = price_minor / 100 / float(rate)
        # A small per-user tag makes the exact amount easy to match in deposit records.
        tag = (int(user_id) + int(plan["id"])) % 9 + 1
        return f"{base + tag / 100:.2f} USDT"
    return t(lang, "crypto_amount_unknown", rub=rub, asset=label)


@router.callback_query(F.data.startswith("manual:pay"))
async def manual_pay(callback: CallbackQuery, services: Services) -> None:
    support = getattr(services.config, "support_url", "https://t.me/your_support")
    lang = await _lang_for(services, callback.from_user)
    parts = (callback.data or "").split(":")
    plan = None
    if len(parts) >= 3 and parts[2].isdigit():
        plan = await repo.get_plan(services.db, int(parts[2]))
    wallets = _crypto_wallets(services)
    if wallets:
        rows = [
            [
                InlineKeyboardButton(
                    text=f"🪙 {label}",
                    callback_data=(
                        f"crypto:net:{int(plan['id']) if plan else 0}:{index}"
                    ),
                    style="primary" if index else "success",
                )
            ]
            for index, label in enumerate(wallets)
        ]
        rows.append([InlineKeyboardButton(text=t(lang, "back"), callback_data="plans")])
        text = t(lang, "crypto_title")
        if plan is not None:
            text += "\n\n" + t(lang, "crypto_choose", plan=plan_title(plan, lang))
        else:
            text += "\n\n" + t(lang, "crypto_manual_note")
        text += "\n\n" + _purchase_notice(services, lang)
        await ui.reply_ui(
            callback,
            text,
            InlineKeyboardMarkup(inline_keyboard=rows),
            db=services.db,
            edit=True,
        )
        await callback.answer()
        return

    text = t(lang, "manual_pay_text")
    text += "\n\n" + _purchase_notice(services, lang)
    address = getattr(services.config, "manual_crypto_address", "")
    if address:
        networks = getattr(
            services.config,
            "manual_crypto_networks",
            "USDT-TRC20 / TON / BEP-20",
        )
        text += "\n\n" + t(
            lang,
            "manual_crypto_line",
            address=html.escape(address),
            networks=html.escape(networks),
        )
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t(lang, "manual_pay_button"),
                    url=support,
                    style="success",
                )
            ],
            [InlineKeyboardButton(text=t(lang, "back"), callback_data="plans")],
        ]
    )
    await ui.reply_ui(callback, text, keyboard, db=services.db, edit=True)
    await callback.answer()


@router.callback_query(F.data.startswith("crypto:net:"))
async def crypto_network(callback: CallbackQuery, services: Services) -> None:
    lang = await _lang_for(services, callback.from_user)
    parts = (callback.data or "").split(":")
    if len(parts) != 4 or not parts[2].isdigit() or not parts[3].isdigit():
        await callback.answer(t(lang, "crypto_bad_network"), show_alert=True)
        return
    plan_id, index = int(parts[2]), int(parts[3])
    wallets = list(_crypto_wallets(services).items())
    if index < 0 or index >= len(wallets):
        await callback.answer(t(lang, "crypto_no_wallets"), show_alert=True)
        return
    label, address = wallets[index]
    plan = await repo.get_plan(services.db, plan_id) if plan_id else None
    amount = await _crypto_amount(
        services, plan, label, lang, callback.from_user.id
    )
    text = f"{t(lang, 'crypto_title')}\n\n"
    if plan is not None:
        text += t(lang, "crypto_plan", plan=html.escape(plan_title(plan, lang))) + "\n"
    text += t(lang, "crypto_network_line", network=html.escape(label)) + "\n"
    text += _purchase_notice(services, lang) + "\n\n"
    text += t(lang, "crypto_address", address=html.escape(address)) + "\n"
    text += t(lang, "crypto_amount", amount=html.escape(amount)) + "\n\n"
    text += t(lang, "crypto_manual_note")
    rows = [
        [
            InlineKeyboardButton(
                text=t(lang, "crypto_paid"),
                callback_data=f"crypto:paid:{plan_id}:{index}",
                style="success",
            )
        ],
        [
            InlineKeyboardButton(
                text=t(lang, "back"),
                callback_data=f"manual:pay:{plan_id}",
            )
        ],
        [InlineKeyboardButton(text=t(lang, "checkout_menu"), callback_data="menu")],
    ]
    await ui.reply_ui(
        callback,
        text,
        InlineKeyboardMarkup(inline_keyboard=rows),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("crypto:paid:"))
async def crypto_paid(callback: CallbackQuery, services: Services) -> None:
    lang = await _lang_for(services, callback.from_user)
    parts = (callback.data or "").split(":")
    if len(parts) != 4 or not parts[2].isdigit() or not parts[3].isdigit():
        await callback.answer(t(lang, "crypto_bad_request"), show_alert=True)
        return
    plan_id, index = int(parts[2]), int(parts[3])
    wallets = list(_crypto_wallets(services).items())
    if index < 0 or index >= len(wallets):
        await callback.answer(t(lang, "crypto_no_wallets"), show_alert=True)
        return
    label, address = wallets[index]
    plan = await repo.get_plan(services.db, plan_id) if plan_id else None
    user = callback.from_user

    if plan is not None and services.crypto is not None:
        try:
            status = await services.crypto.check_and_grant(user.id, plan, label)
        except Exception:  # noqa: BLE001 - the background loop retries
            log.exception("crypto auto-check failed")
            status = "pending"
        if status == "granted":
            await callback.answer(t(lang, "crypto_paid_found"), show_alert=True)
            return
        if status == "duplicate":
            await callback.answer(
                t(lang, "crypto_paid_duplicate"), show_alert=True
            )
            return
        if status == "expired":
            await callback.answer(t(lang, "crypto_expired"), show_alert=True)
            return
        # The deposit is not visible yet. Notify the admin only on the first
        # press of "I paid"; the background loop keeps checking afterwards.
        request = await repo.get_crypto_request(
            services.db, user_id=user.id, plan_id=int(plan["id"])
        )
        if request is not None and request["notified_at"]:
            await callback.answer(t(lang, "crypto_paid_wait"), show_alert=True)
            return
        plan_text = plan_title(plan, lang)
        await notify_admins(
            services.bot,
            services.config.admin_ids,
            "🪙 <b>Крипто-платёж ожидает поступления</b>\n\n"
            f"👤 {html.escape(user.first_name or '')} "
            f"@{html.escape(user.username or '—')} · <code>{user.id}</code>\n"
            f"📦 Тариф: <b>{html.escape(plan_text)}</b>\n"
            f"🌐 Сеть: <b>{html.escape(label)}</b>\n"
            f"📍 Адрес: <code>{html.escape(address)}</code>\n\n"
            "Бот проверяет депозит автоматически — подтверждать ничего не нужно.",
        )
        if request is not None:
            await repo.mark_crypto_request_notified(
                services.db, user_id=user.id, plan_id=int(plan["id"])
            )
        await callback.answer(t(lang, "crypto_paid_wait"), show_alert=True)
        return

    plan_text = plan_title(plan, lang) if plan is not None else "—"
    await notify_admins(
        services.bot,
        services.config.admin_ids,
        "🪙 <b>Заявка на крипто-оплату</b>\n\n"
        f"👤 {html.escape(user.first_name or '')} "
        f"@{html.escape(user.username or '—')} · <code>{user.id}</code>\n"
        f"📦 Тариф: <b>{html.escape(plan_text)}</b>\n"
        f"🌐 Сеть: <b>{html.escape(label)}</b>\n"
        f"📍 Адрес: <code>{html.escape(address)}</code>\n\n"
        "Проверь поступление и выдай доступ.",
    )
    await callback.answer(t(lang, "crypto_paid_sent"), show_alert=True)


@router.callback_query(F.data == "plans")
async def show_plans(
    callback: CallbackQuery, state: FSMContext, services: Services
) -> None:
    await state.clear()
    lang = await _lang_for(services, callback.from_user)
    plans = await repo.list_plans(services.db)
    if not plans:
        await ui.reply_ui(
            callback,
            t(lang, "plans_none"),
            await _menu_for_user(services, callback.from_user.id, lang),
            db=services.db,
            edit=True,
        )
        await callback.answer()
        return

    prices = await _discounted_prices(services, callback.from_user.id, plans)
    await ui.reply_ui(
        callback,
        t(lang, "plans_title")
        + "\n\n"
        + plans_price_text(plans, lang, prices)
        + "\n\n"
        + t(lang, "plans_help"),
        plans_keyboard(plans, lang, prices),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("plan:"))
async def choose_plan(callback: CallbackQuery, services: Services) -> None:
    plan_id = int(callback.data.split(":", 1)[1])
    plan = await repo.get_plan(services.db, plan_id)
    if plan is None or not plan["active"]:
        await callback.answer(
            t(await _lang_for(services, callback.from_user), "plan_unavailable"),
            show_alert=True,
        )
        return

    user_id = callback.from_user.id
    lang = await _lang_for(services, callback.from_user)
    if await services.access.is_in_chat(user_id):
        member = await repo.get_member(services.db, user_id)
        origin = member["origin"] if member is not None else "unknown"
        access_until = await repo.access_until(services.db, user_id)

        if origin == "external":
            text = t(lang, "plan_external")
        elif access_until > now_ts():
            text = t(lang, "plan_renew", until=format_until(access_until))
        else:
            # Member of the chat without a bot entitlement: skip the misleading
            # "already have access" screen and go straight to payment methods.
            await select_provider(callback, services, plan)
            return

        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=t(lang, "continue_payment"),
                        callback_data=f"buy:{plan_id}",
                        style="success",
                    )
                ],
                [
                    InlineKeyboardButton(
                        text=t(lang, "back"), callback_data="plans"
                    )
                ],
            ]
        )
        await ui.reply_ui(callback, text, keyboard, db=services.db, edit=True)
        await callback.answer()
        return

    await select_provider(callback, services, plan)


@router.callback_query(F.data.startswith("buy:"))
async def buy_anyway(callback: CallbackQuery, services: Services) -> None:
    plan_id = int(callback.data.split(":", 1)[1])
    plan = await repo.get_plan(services.db, plan_id)
    if plan is None or not plan["active"]:
        await callback.answer(
            t(await _lang_for(services, callback.from_user), "plan_unavailable"),
            show_alert=True,
        )
        return
    await select_provider(callback, services, plan)


@router.callback_query(F.data.startswith("pay:"))
async def pay_with_provider(callback: CallbackQuery, services: Services) -> None:
    parts = callback.data.split(":")
    if len(parts) != 3:
        await callback.answer(
            t(await _lang_for(services, callback.from_user), "pay_bad_method"),
            show_alert=True,
        )
        return
    plan_id, provider = int(parts[1]), parts[2]
    plan = await repo.get_plan(services.db, plan_id)
    if plan is None or not plan["active"]:
        await callback.answer(
            t(await _lang_for(services, callback.from_user), "plan_unavailable"),
            show_alert=True,
        )
        return
    await checkout(callback, services, plan, provider)


async def select_provider(callback: CallbackQuery, services: Services, plan) -> None:
    lang = await _lang_for(services, callback.from_user)
    base_providers = services.payments.available_for_plan(plan)
    providers = await services.payments.available_for_user(
        callback.from_user.id, plan
    )
    if not providers:
        await ui.reply_ui(
            callback,
            t(lang, "provider_none"),
            await _menu_for_user(services, callback.from_user.id, lang),
            db=services.db,
            edit=True,
        )
        await callback.answer()
        return

    if len(providers) == 1:
        await checkout(callback, services, plan, providers[0])
        return

    rows: list[list[InlineKeyboardButton]] = []
    for idx, provider in enumerate(providers):
        icon = PROVIDER_ICONS.get(provider, "💳")
        try:
            charge, currency = await services.payments.plan_charge(
                callback.from_user.id, plan, provider
            )
            if provider == "tribute_link":
                price = t(lang, "via_link")
            elif currency == "XTR":
                price = f"{int(charge)} ⭐"
            else:
                price = format_money(int(charge * 100), currency.lower())
        except Exception:  # noqa: BLE001 - keep the button even if the quote fails
            price = ""
        style = "success" if idx == 0 else "primary"
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{icon} {services.payments.provider_title(provider, lang)}"
                    + (f" — {price}" if price else ""),
                    callback_data=f"pay:{plan['id']}:{provider}",
                    style=style,
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=t(lang, "manual_pay_button"),
                callback_data=f"manual:pay:{plan['id']}",
                style="primary",
            )
        ]
    )
    rows.append(
        [InlineKeyboardButton(text=t(lang, "promo_button"), callback_data="promo:enter")]
    )
    rows.append([InlineKeyboardButton(text=t(lang, "back"), callback_data="plans")])
    text = t(lang, "provider_select", plan=plan_title(plan, lang))
    _, discount, promo_code = await services.payments.effective_price(
        callback.from_user.id, plan
    )
    if promo_code and discount and "tribute_link" in base_providers:
        text += "\n\n" + t(lang, "promo_tribute_note")
    await ui.reply_ui(
        callback,
        text,
        InlineKeyboardMarkup(inline_keyboard=rows),
        db=services.db,
        edit=True,
    )
    await callback.answer()


async def _tribute_link_text(services: Services, lang: str) -> str:
    plans = await repo.list_plans(services.db)
    if not plans:
        return t(lang, "tribute_link_text")
    lines = [t(lang, "tribute_link_header")]
    for plan in plans:
        lines.append(
            f"• {plan_title(plan, lang)} — "
            f"{format_money(int(plan['price']), str(plan['currency']))}"
        )
    lines.extend(["", t(lang, "tribute_link_footer")])
    return "\n".join(lines)


async def checkout(
    callback: CallbackQuery, services: Services, plan, provider: str | None = None
) -> None:
    lang = await _lang_for(services, callback.from_user)
    await callback.answer(t(lang, "checkout_creating"))
    try:
        result = await services.payments.create_checkout(
            callback.from_user.id, plan, provider
        )
    except CheckoutError as exc:
        log.exception("checkout failed")
        await ui.reply_ui(
            callback,
            t(lang, "checkout_error", error=exc),
            await _menu_for_user(services, callback.from_user.id, lang),
            db=services.db,
        )
        return

    provider_title = services.payments.provider_title(result.provider, lang)
    if result.provider == "tribute_link":
        text = (
            await _tribute_link_text(services, lang)
            + "\n\n"
            + _purchase_notice(services, lang)
        )
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=t(lang, "tribute_link_button"),
                        url=result.url,
                        style="success",
                    )
                ],
                [InlineKeyboardButton(text=t(lang, "checkout_menu"), callback_data="menu")],
            ]
        )
        await ui.reply_ui(callback, text, keyboard, db=services.db)
        return

    charge = f"{result.charge_amount} {result.charge_currency}"
    is_key = str(plan["code"]).startswith("key_")
    text = f"💎 <b>{plan_title(plan, lang)}</b>\n\n"
    if not is_key:
        text += f"{t(lang, 'checkout_days', days=int(plan['days']))}\n"
    text += (
        f"{t(lang, 'checkout_method', provider=provider_title)}\n"
        f"{t(lang, 'checkout_amount', amount=charge)}\n\n"
        f"{t(lang, 'checkout_auto_key' if is_key else 'checkout_auto')}"
        + "\n\n"
        + _purchase_notice(services, lang)
    )
    keyboard_rows = [
        [
            InlineKeyboardButton(
                text=t(lang, "checkout_pay_button"),
                url=result.url,
                style="success",
            )
        ]
    ]
    if result.provider == "cryptobot":
        keyboard_rows.append(
            [
                InlineKeyboardButton(
                    text=t(lang, "checkout_check"),
                    callback_data=f"order:check:{result.order_id}",
                    style="primary",
                )
            ]
        )
    keyboard_rows.append(
        [InlineKeyboardButton(text=t(lang, "checkout_menu"), callback_data="menu")]
    )
    keyboard = InlineKeyboardMarkup(inline_keyboard=keyboard_rows)
    await ui.reply_ui(callback, text, keyboard, db=services.db)


@router.callback_query(F.data.startswith("order:check:"))
async def order_check(callback: CallbackQuery, services: Services) -> None:
    """Check a CryptoBot invoice immediately instead of waiting for reconcile."""
    lang = await _lang_for(services, callback.from_user)
    try:
        order_id = int((callback.data or "").split(":", 2)[2])
    except (IndexError, ValueError):
        await callback.answer(t(lang, "pay_bad_method"), show_alert=True)
        return
    order = await repo.get_order_by_id(services.db, order_id)
    if order is None or int(order["user_id"]) != callback.from_user.id:
        await callback.answer(t(lang, "pay_bad_method"), show_alert=True)
        return
    if str(order["status"]) == "paid":
        await callback.answer(t(lang, "crypto_paid_found"), show_alert=True)
        return
    if (
        str(order["provider"]) != "cryptobot"
        or services.payments is None
        or services.payments.cryptobot is None
        or not order["external_id"]
    ):
        await callback.answer(t(lang, "crypto_paid_wait"), show_alert=True)
        return
    try:
        invoice = await services.payments.cryptobot.get_invoice(
            str(order["external_id"])
        )
    except Exception:  # noqa: BLE001 - reconcile retries in the background
        log.exception("order check failed order=%s", order_id)
        invoice = None
    if invoice is not None and invoice.get("status") == "paid":
        try:
            await services.payments.handle_cryptobot_event({"payload": invoice})
        except Exception:  # noqa: BLE001 - reconcile retries, the user just waits
            log.exception("order check grant failed order=%s", order_id)
            await callback.answer(t(lang, "crypto_paid_wait"), show_alert=True)
            return
        await callback.answer(t(lang, "crypto_paid_found"), show_alert=True)
        return
    await callback.answer(t(lang, "crypto_paid_wait"), show_alert=True)


async def _render_my_subscription(
    event: Message | CallbackQuery,
    services: Services,
    *,
    banner: str | None = None,
    edit: bool = False,
) -> None:
    user_id = event.from_user.id
    lang = await _lang_for(services, event.from_user)
    now = now_ts()
    access_until = await repo.access_until(services.db, user_id)
    order = await repo.get_latest_paid_order(services.db, user_id)
    member = await repo.get_member(services.db, user_id)
    origin = member["origin"] if member is not None else "unknown"
    in_chat = await services.access.is_in_chat(user_id)

    origin_text = {
        "bot": t(lang, "my_origin_bot"),
        "external": t(lang, "my_origin_external"),
        "unknown": t(lang, "my_origin_unknown"),
    }.get(origin, origin)

    if access_until > now:
        access_text = t(lang, "my_access_active", until=format_until(access_until))
    else:
        access_text = t(lang, "my_access_none")

    is_recurring = bool(
        order is not None
        and order["provider"] == "tribute"
        and order["period"] != "onetime"
    )
    if order is not None and access_until > now:
        if is_recurring:
            renew_text = t(
                lang, "my_renew_on" if order["auto_renew"] else "my_renew_off"
            )
        else:
            renew_text = t(lang, "my_renew_manual")
    else:
        renew_text = "—"

    lines = []
    if banner:
        lines.append(banner)
        lines.append("")
    lines.extend(
        [
            t(lang, "my_title"),
            "",
            t(lang, "my_status", status=access_text),
            t(lang, "my_renew", renew=renew_text),
            t(lang, "my_in_chat", value=t(lang, "yes" if in_chat else "no")),
            t(lang, "my_origin", origin=origin_text),
        ]
    )

    rows: list[list[InlineKeyboardButton]] = []
    if access_until > now and not in_chat:
        rows.append(
            [
                InlineKeyboardButton(
                    text=t(lang, "my_enter"),
                    callback_data="sub:invite",
                    style="success",
                )
            ]
        )
    if (
        order is not None
        and access_until > now
        and is_recurring
        and order["auto_renew"]
    ):
        rows.append(
            [
                InlineKeyboardButton(
                    text=t(lang, "my_cancel"),
                    callback_data="sub:cancel",
                    style="danger",
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=t(lang, "my_buy"),
                callback_data="plans",
                style="primary",
            )
        ]
    )
    rows.append([InlineKeyboardButton(text=t(lang, "back"), callback_data="menu")])

    await ui.reply_ui(
        event,
        "\n".join(lines),
        InlineKeyboardMarkup(inline_keyboard=rows),
        db=services.db,
        edit=edit,
    )


@router.callback_query(F.data == "my")
@router.message(Command("my"))
async def my_subscription(event: Message | CallbackQuery, services: Services) -> None:
    is_cb = isinstance(event, CallbackQuery)
    await _render_my_subscription(event, services, edit=is_cb)
    if is_cb:
        await event.answer()


@router.callback_query(F.data == "sub:invite")
async def sub_invite(callback: CallbackQuery, services: Services) -> None:
    user_id = callback.from_user.id
    lang = await _lang_for(services, callback.from_user)
    if await repo.access_until(services.db, user_id) <= now_ts():
        await callback.answer(t(lang, "sub_inactive"), show_alert=True)
        return
    await services.access.send_invite(user_id, force=True, reason="my_menu")
    await callback.answer(t(lang, "link_sent"))


@router.message(Command("cancel"))
@router.callback_query(F.data == "sub:cancel")
async def cancel_subscription(event: Message | CallbackQuery, services: Services) -> None:
    user_id = event.from_user.id
    lang = await _lang_for(services, event.from_user)
    changed, status, until = await services.payments.cancel_subscription(user_id)
    if status == "no_subscription":
        banner = t(lang, "cancel_no_sub")
    elif status == "already_canceled":
        banner = t(lang, "cancel_already", until=format_until(until))
    elif status == "no_auto_renew":
        banner = t(lang, "cancel_onetime", until=format_until(until))
    elif status == "tribute_unavailable":
        banner = t(lang, "cancel_tribute_down")
    elif status == "tribute_error":
        banner = t(lang, "cancel_tribute_error")
    else:
        banner = t(lang, "cancel_ok", until=format_until(until))
    is_cb = isinstance(event, CallbackQuery)
    await _render_my_subscription(event, services, banner=banner, edit=is_cb)
    if is_cb:
        await event.answer(
            t(lang, "cancel_done" if changed else "no_changes")
        )


@router.message(Command("resume"))
@router.callback_query(F.data == "sub:resume")
async def resume_subscription(event: Message | CallbackQuery, services: Services) -> None:
    user_id = event.from_user.id
    lang = await _lang_for(services, event.from_user)
    changed, status, until = await services.payments.resume_subscription(user_id)
    if status == "no_subscription":
        banner = t(lang, "resume_no_sub")
    elif status == "already_active":
        banner = t(lang, "resume_already", until=format_until(until))
    elif status == "tribute_resume_unsupported":
        banner = t(lang, "resume_unsupported")
    elif status == "no_auto_renew":
        banner = t(lang, "resume_onetime", until=format_until(until))
    else:
        banner = t(lang, "resume_ok", until=format_until(until))
    is_cb = isinstance(event, CallbackQuery)
    await _render_my_subscription(event, services, banner=banner, edit=is_cb)
    if is_cb:
        await event.answer(
            t(lang, "resume_done" if changed else "no_changes")
        )


@router.callback_query(F.data == "ref")
@router.message(Command("ref"))
async def referral(event: Message | CallbackQuery, services: Services) -> None:
    user_id = event.from_user.id
    lang = await _lang_for(services, event.from_user)
    stats = await repo.referral_stats(services.db, user_id)
    username = services.config.bot_username
    link = (
        f"https://t.me/{username}?start=ref{user_id}"
        if username
        else t(lang, "ref_no_username")
    )
    milestone = max(
        1, int(getattr(services.config, "referral_milestone_count", 2) or 2)
    )
    paid = int(stats["rewarded"])
    progress = (
        t(lang, "ref_progress", paid=min(paid, milestone), total=milestone)
        if paid < milestone
        else t(lang, "ref_milestone_done")
    )
    text = t(
        lang,
        "ref_text",
        link=link,
        invited=stats["invited"],
        rewarded=stats["rewarded"],
        bonus_days=stats["bonus_days"],
        count=milestone,
    ) + "\n\n" + progress
    rows: list[list[InlineKeyboardButton]] = []
    if username:
        share_url = (
            "https://t.me/share/url?url="
            + quote(link, safe="")
            + "&text="
            + quote(t(lang, "ref_share_text"), safe="")
        )
        rows.append(
            [
                InlineKeyboardButton(
                    text=t(lang, "ref_share"), url=share_url, style="success"
                )
            ]
        )
    rows.append([InlineKeyboardButton(text=t(lang, "back"), callback_data="menu")])
    is_cb = isinstance(event, CallbackQuery)
    await ui.reply_ui(
        event,
        text,
        InlineKeyboardMarkup(inline_keyboard=rows),
        db=services.db,
        edit=is_cb,
    )
    if is_cb:
        await event.answer()


@router.callback_query(F.data == "docs")
@router.message(Command("docs"))
async def documents(event: Message | CallbackQuery, services: Services) -> None:
    cfg = services.config
    user = event.from_user
    lang = await _lang_for(services, user)
    privacy_url = _doc_url(cfg, lang, "privacy")
    terms_url = _doc_url(cfg, lang, "terms")
    rows: list[list[InlineKeyboardButton]] = []
    if privacy_url:
        rows.append(
            [InlineKeyboardButton(text=t(lang, "docs_privacy"), url=privacy_url)]
        )
    if terms_url:
        rows.append(
            [InlineKeyboardButton(text=t(lang, "docs_terms"), url=terms_url)]
        )
    if cfg.support_url:
        rows.append(
            [InlineKeyboardButton(text=t(lang, "docs_support"), url=cfg.support_url)]
        )
    rows.append([InlineKeyboardButton(text=t(lang, "docs_back"), callback_data="menu")])
    text = t(lang, "docs_text")
    is_cb = isinstance(event, CallbackQuery)
    await ui.reply_ui(
        event,
        text,
        InlineKeyboardMarkup(inline_keyboard=rows),
        db=services.db,
        edit=is_cb,
    )
    if is_cb:
        await event.answer()


@router.callback_query(F.data == "promo:enter")
@router.message(Command("promo"))
async def promo_enter(
    event: Message | CallbackQuery, state: FSMContext, services: Services
) -> None:
    lang = await _lang_for(services, event.from_user)
    is_cb = isinstance(event, CallbackQuery)
    await state.set_state(PromoStates.waiting)
    await ui.reply_ui(
        event,
        t(lang, "promo_enter"),
        InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=t(lang, "promo_cancel"), callback_data="menu")]
            ]
        ),
        db=services.db,
        edit=is_cb,
    )
    if is_cb:
        await event.answer()


@router.message(StateFilter(PromoStates.waiting), F.text)
async def promo_code(message: Message, state: FSMContext, services: Services) -> None:
    if message.from_user is None:
        return
    code = (message.text or "").strip().upper()
    lang = await _lang_for(services, message.from_user)
    await state.clear()
    if not code or code.startswith("/"):
        await ui.reply_ui(
            message,
            t(lang, "promo_cancelled"),
            await _menu_for_user(services, message.from_user.id, lang),
            db=services.db,
        )
        return

    promo = await repo.get_promo(services.db, code)
    if promo is None or not promo["active"]:
        await ui.reply_ui(
            message,
            t(lang, "promo_not_found"),
            await _menu_for_user(services, message.from_user.id, lang),
            db=services.db,
        )
        return

    if promo["kind"] == "days":
        # /promo can be the first interaction, before /start created the user row.
        await repo.upsert_user(
            services.db,
            message.from_user.id,
            message.from_user.username,
            message.from_user.first_name,
            message.from_user.language_code,
        )
        ok, reason, days = await repo.redeem_gift_promo(
            services.db, code=code, user_id=message.from_user.id
        )
        if not ok:
            reason_text = t(
                lang,
                {
                    "expired": "promo_expired",
                    "used_up": "promo_limit",
                    "already_used": "promo_used",
                }.get(reason, "promo_unavailable"),
            )
            await ui.reply_ui(
                message,
                t(lang, "promo_failed", reason=reason_text),
                await _menu_for_user(services, message.from_user.id, lang),
                db=services.db,
            )
            return
        await repo.create_manual_entitlement(
            services.db,
            user_id=message.from_user.id,
            days=days,
            admin_id=0,
        )
        await ui.reply_ui(
            message,
            t(lang, "promo_days_ok", days=days),
            await _menu_for_user(services, message.from_user.id, lang),
            db=services.db,
        )
        return

    if promo["kind"] in {"discount", "fixed"}:
        ok = await repo.set_user_promo(
            services.db, user_id=message.from_user.id, code=code
        )
        if not ok:
            await ui.reply_ui(
                message,
                t(lang, "promo_discount_failed"),
                await _menu_for_user(services, message.from_user.id, lang),
                db=services.db,
            )
            return
        if promo["kind"] == "fixed":
            text = t(
                lang,
                "promo_fixed_ok",
                amount=f"${int(promo['value']) / 100:.2f}",
            )
        else:
            text = t(lang, "promo_discount_ok", percent=int(promo["value"]))
        await ui.reply_ui(
            message,
            text,
            await _menu_for_user(services, message.from_user.id, lang),
            db=services.db,
        )
        return

    await ui.reply_ui(
        message,
        t(lang, "promo_unknown"),
        await _menu_for_user(services, message.from_user.id, lang),
        db=services.db,
    )


@router.pre_checkout_query()
async def pre_checkout(query: PreCheckoutQuery, services: Services) -> None:
    await services.payments.handle_pre_checkout(query)


@router.message(F.successful_payment)
async def successful_payment(message: Message, services: Services) -> None:
    await services.payments.handle_successful_payment(message)


@router.callback_query(F.data == "help")
async def help_callback(callback: CallbackQuery, services: Services) -> None:
    cfg = services.config
    lang = await _lang_for(services, callback.from_user)
    menu = await _menu_for_user(services, callback.from_user.id, lang)
    rows = list(menu.inline_keyboard)
    if cfg.support_url:
        rows.insert(
            0,
            [
                InlineKeyboardButton(
                    text=t(lang, "help_contact"),
                    url=cfg.support_url,
                    style="success",
                )
            ],
        )
    await ui.reply_ui(
        callback,
        t(lang, "help_text"),
        InlineKeyboardMarkup(inline_keyboard=rows),
        db=services.db,
        edit=True,
    )
    await callback.answer()


@router.message(Command("id"))
async def my_id(message: Message, services: Services) -> None:
    user = message.from_user
    if user is None:
        return
    lang = await _lang_for(services, user)
    await ui.reply_ui(
        message,
        t(lang, "id_text", id=user.id),
        await _menu_for_user(services, user.id, lang),
        db=services.db,
    )


@router.message(F.chat.type == "private")
async def fallback(message: Message, services: Services) -> None:
    if message.from_user and message.from_user.id in services.config.admin_ids:
        # Admins use commands and the panel; do not nag them with /start.
        return
    user_id = message.from_user.id if message.from_user else 0
    lang = await _lang_for(services, message.from_user) if message.from_user else "ru"
    await ui.reply_ui(
        message,
        t(lang, "press_start"),
        await _menu_for_user(services, user_id, lang),
        db=services.db,
    )
