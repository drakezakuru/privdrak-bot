"""Checkout creation and webhook processing for Tribute, CryptoBot, Lolz and Stars."""

from __future__ import annotations

import html
import logging
import math
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import LabeledPrice

from .. import repo, ui
from ..config import Config
from ..db import Database
from ..domain import (
    customer_id_for,
    format_money,
    format_until,
    next_entitlement_end,
    now_ts,
    parse_customer_id,
    parse_iso_ts,
    parse_price_to_minor,
)
from ..i18n import plan_title, t, user_lang
from ..providers import CryptoBotProvider, LolzProvider, ProviderError, XRocketProvider
from ..tribute import TributeClient, TributeError
from .access import AccessService
from .notify import notify_admins

log = logging.getLogger(__name__)

PROVIDER_TITLES = {
    "tribute": "Tribute",
    "tribute_link": "Tribute (ссылка)",
    "cryptobot": "CryptoBot",
    "lolz": "Lolz",
    "xrocket": "xRocket",
    "stars": "Telegram Stars",
}


class CheckoutError(RuntimeError):
    pass


class WebhookRejected(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class Checkout:
    order_id: int
    provider: str
    external_id: str
    url: str
    charge_amount: str
    charge_currency: str


class PaymentService:
    def __init__(
        self,
        *,
        config: Config,
        db: Database,
        bot: Bot,
        access: AccessService,
        tribute: TributeClient | None = None,
        cryptobot: CryptoBotProvider | None = None,
        lolz: LolzProvider | None = None,
        xrocket: XRocketProvider | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.bot = bot
        self.access = access
        self.tribute = tribute
        self.cryptobot = cryptobot
        self.lolz = lolz
        self.xrocket = xrocket

    # ── provider selection ────────────────────────────────────────────────

    def provider_title(self, provider: str, lang: str = "ru") -> str:
        if provider == "tribute_link":
            return t(lang, "provider_tribute_link")
        return PROVIDER_TITLES.get(provider, provider)

    async def _lang(self, user_id: int) -> str:
        user_row = await repo.get_user(self.db, user_id)
        return user_lang(user_row) if user_row else "ru"

    def available_for_plan(self, plan: Any) -> list[str]:
        available: list[str] = []
        if self.tribute is not None:
            available.append("tribute")
        if getattr(self.config, "tribute_subscription_url", "") and str(
            plan["period"]
        ) != "weekly":
            available.append("tribute_link")
        if self.cryptobot is not None:
            try:
                self._cryptobot_charge(plan)
                available.append("cryptobot")
            except ProviderError:
                pass
        if self.lolz is not None:
            try:
                self._lolz_charge(plan)
                available.append("lolz")
            except ProviderError:
                pass
        if self.xrocket is not None:
            try:
                self._xrocket_charge(plan)
                available.append("xrocket")
            except ProviderError:
                pass
        if getattr(self.config, "stars_enabled", False):
            try:
                self._stars_charge(plan)
                available.append("stars")
            except ProviderError:
                pass
        return available

    async def available_for_user(self, user_id: int, plan: Any) -> list[str]:
        """Payment methods available for the plan.

        The Tribute subscription link applies the promo code on Tribute's side
        (the code is passed in the URL), so it stays available.
        """
        return self.available_for_plan(plan)

    async def effective_price(
        self, user_id: int, plan: Any, provider: str | None = None
    ) -> tuple[int, int, str | None]:
        """Return (price_minor, discount_percent, promo_code) for the next purchase."""
        price = int(plan["price"])
        promo_price, promo_percent, promo_code = await self._promo_price(
            user_id, plan, price
        )
        first_price = await self._first_purchase_price(user_id, plan, price, provider)
        if first_price is not None and (
            promo_code is None or first_price < promo_price
        ):
            percent = max(1, round((price - first_price) * 100 / price))
            return first_price, percent, None
        if promo_code is not None:
            return promo_price, promo_percent, promo_code
        return price, 0, None

    async def _promo_price(
        self, user_id: int, plan: Any, price: int
    ) -> tuple[int, int, str | None]:
        promo = await repo.get_user_promo(self.db, user_id)
        if promo is None:
            return price, 0, None
        now = now_ts()
        if promo["expires_at"] and int(promo["expires_at"]) < now:
            return price, 0, None
        if (
            promo["max_uses"]
            and int(promo["uses"]) >= int(promo["max_uses"])
        ):
            return price, 0, None
        if await repo.promo_used_by_user(
            self.db, code=str(promo["code"]), user_id=user_id
        ):
            return price, 0, None
        kind = str(promo["kind"])
        if kind == "fixed":
            discount_minor = self._fixed_discount_minor(
                int(promo["value"]), str(plan["currency"])
            )
            if discount_minor <= 0 or price <= 0:
                return price, 0, None
            discounted = max(1, price - discount_minor)
            percent = max(1, round((price - discounted) * 100 / price))
            return discounted, percent, str(promo["code"])
        if kind != "discount":
            return price, 0, None
        discount = max(0, min(100, int(promo["value"])))
        if discount <= 0:
            return price, 0, None
        discounted = max(1, round(price * (100 - discount) / 100))
        return discounted, discount, str(promo["code"])

    def _first_purchase_percent(self, plan_code: str) -> int:
        """Resolve the first-purchase discount for a plan code.

        FIRST_PURCHASE_DISCOUNTS is comma-separated ``plan=percent`` pairs;
        the legacy single plan/percent pair is used when it is empty.
        """
        raw = str(getattr(self.config, "first_purchase_discounts", "") or "")
        mapping: dict[str, int] = {}
        for part in raw.split(","):
            if "=" not in part:
                continue
            code, value = part.split("=", 1)
            code = code.strip()
            try:
                percent = int(value.strip())
            except ValueError:
                continue
            if code and 0 < percent < 100:
                mapping[code] = percent
        if not mapping:
            percent = int(
                getattr(self.config, "first_purchase_discount_percent", 0) or 0
            )
            legacy_code = str(getattr(self.config, "first_purchase_plan", "") or "")
            if legacy_code and 0 < percent < 100:
                mapping[legacy_code] = percent
        return mapping.get(plan_code, 0)

    async def _first_purchase_price(
        self, user_id: int, plan: Any, price: int, provider: str | None
    ) -> int | None:
        """Discount the configured plans for a user who never paid for access."""
        percent = self._first_purchase_percent(str(plan["code"]))
        if percent <= 0:
            return None
        if provider == "tribute_link":
            # Tribute charges its own page price; the bot cannot discount it.
            return None
        if await repo.has_paid_subscription(self.db, user_id):
            return None
        return max(1, round(price * (100 - percent) / 100))

    def _fixed_discount_minor(self, value_usd_minor: int, currency: str) -> int:
        """Convert a fixed USD discount (in cents) into the plan's minor units."""
        currency = currency.lower()
        if currency == "usd":
            return value_usd_minor
        if currency == "rub":
            rate = self.config.cryptopay_rub_per_usdt
            if not rate:
                return 0
            return int(
                (Decimal(value_usd_minor) * Decimal(str(rate))).to_integral_value()
            )
        return 0

    async def plan_charge(
        self, user_id: int, plan: Any, provider: str
    ) -> tuple[Decimal, str]:
        price, _, _ = await self.effective_price(user_id, plan, provider=provider)
        if provider == "tribute":
            return Decimal(price) / 100, str(plan["currency"]).upper()
        if provider == "tribute_link":
            return Decimal(price) / 100, str(plan["currency"]).upper()
        if provider == "cryptobot":
            return self._cryptobot_charge(plan, price)
        if provider == "lolz":
            return self._lolz_charge(plan, price)
        if provider == "xrocket":
            return self._xrocket_charge(plan, price)
        if provider == "stars":
            stars, _ = self._stars_charge(plan, price)
            return Decimal(stars), "XTR"
        raise ProviderError(f"unknown provider {provider}")

    def _cryptobot_charge(
        self, plan: Any, price_minor: int | None = None, lang: str = "ru"
    ) -> tuple[Decimal, str]:
        amount = Decimal(price_minor if price_minor is not None else int(plan["price"])) / 100
        currency = str(plan["currency"]).lower()
        if currency == "rub":
            rate = self.config.cryptopay_rub_per_usdt
            if rate is None:
                raise ProviderError(
                    t(lang, "err_rate_missing", provider="CryptoBot")
                )
            charge = (amount / Decimal(str(rate))).quantize(Decimal("0.01"))
        elif currency == "usd":
            charge = amount.quantize(Decimal("0.01"))
        else:
            raise ProviderError(
                t(lang, "err_currency_unsupported", provider="CryptoBot")
            )
        if charge <= 0:
            raise ProviderError(t(lang, "err_zero_amount", provider="CryptoBot"))
        return charge, self.config.cryptopay_asset

    def _lolz_charge(
        self, plan: Any, price_minor: int | None = None, lang: str = "ru"
    ) -> tuple[Decimal, str]:
        currency = str(plan["currency"]).upper()
        if currency not in {"RUB", "USD"}:
            raise ProviderError(t(lang, "err_currency_unsupported", provider="Lolz"))
        amount = Decimal(price_minor if price_minor is not None else int(plan["price"])) / 100
        if amount <= 0:
            raise ProviderError(t(lang, "err_zero_amount", provider="Lolz"))
        return amount, currency

    def _xrocket_charge(
        self, plan: Any, price_minor: int | None = None, lang: str = "ru"
    ) -> tuple[Decimal, str]:
        """xRocket Pay invoices are issued in USD/USDT (1:1, provider fee on top)."""
        currency = str(plan["currency"]).upper()
        amount = Decimal(price_minor if price_minor is not None else int(plan["price"])) / 100
        if currency == "USD":
            usd = amount
        elif currency == "RUB":
            rate = self.config.cryptopay_rub_per_usdt
            if not rate:
                raise ProviderError(t(lang, "err_rate_missing", provider="xRocket"))
            usd = (amount / Decimal(str(rate))).quantize(Decimal("0.01"))
        else:
            raise ProviderError(t(lang, "err_currency_unsupported", provider="xRocket"))
        if usd < 1 or usd > 1000:
            raise ProviderError(t(lang, "err_xrocket_amount", provider="xRocket"))
        return usd.quantize(Decimal("0.01")), "USDT"

    def _apply_stars_markup(self, stars: int) -> int:
        """Stars are priced above the cash price (STARS_MARKUP_PERCENT, default 25%)."""
        percent = int(getattr(self.config, "stars_markup_percent", 25) or 0)
        if percent <= 0:
            return max(1, stars)
        return max(1, math.ceil(stars * (100 + percent) / 100))

    def _stars_charge(
        self, plan: Any, price_minor: int | None = None, lang: str = "ru"
    ) -> tuple[int, str]:
        fixed = int(plan["stars_amount"] or 0)
        base_price = int(plan["price"])
        if fixed > 0:
            if price_minor is not None and base_price > 0 and price_minor != base_price:
                fixed = max(1, math.ceil(fixed * price_minor / base_price))
            return self._apply_stars_markup(fixed), "XTR"
        amount = Decimal(price_minor if price_minor is not None else int(plan["price"])) / 100
        currency = str(plan["currency"]).lower()
        if currency == "rub":
            rate = self.config.cryptopay_rub_per_usdt
            if rate is None:
                raise ProviderError(t(lang, "err_rate_missing", provider="Stars"))
            usd = amount / Decimal(str(rate))
        elif currency == "usd":
            usd = amount
        else:
            raise ProviderError(t(lang, "err_currency_unsupported", provider="Stars"))
        stars = max(1, math.ceil(float(usd) * float(getattr(self.config, "stars_per_usd", 80.0))))
        return self._apply_stars_markup(stars), "XTR"

    # ── checkout ──────────────────────────────────────────────────────────

    async def create_checkout(
        self, user_id: int, plan: Any, provider: str | None = None
    ) -> Checkout:
        lang = await self._lang(user_id)
        available = self.available_for_plan(plan)
        if not available:
            raise CheckoutError(t(lang, "checkout_err_no_methods"))
        provider = provider or available[0]
        if provider not in available:
            raise CheckoutError(
                t(lang, "checkout_err_method_unavailable", provider=provider)
            )

        if provider == "tribute_link":
            amount, discount, promo_code = int(plan["price"]), 0, None
        else:
            amount, discount, promo_code = await self.effective_price(
                user_id, plan, provider=provider
            )
            if promo_code and not await repo.reserve_promo(
                self.db, user_id=user_id, code=promo_code
            ):
                amount, discount, promo_code = int(plan["price"]), 0, None
        currency = str(plan["currency"])
        period = str(plan["period"])
        order_id = await repo.create_order(
            self.db,
            user_id=user_id,
            plan_id=int(plan["id"]),
            amount=amount,
            currency=currency,
            period=period,
            provider=provider,
            promo_code=promo_code,
            discount_percent=discount,
            auto_renew=(provider == "tribute" and period != "onetime"),
        )

        try:
            if provider == "tribute":
                return await self._checkout_tribute(
                    order_id, user_id, plan, amount, lang
                )
            if provider == "tribute_link":
                return await self._checkout_tribute_link(
                    order_id, user_id, plan, amount, lang
                )
            if provider == "cryptobot":
                return await self._checkout_cryptobot(order_id, plan, amount, lang)
            if provider == "lolz":
                return await self._checkout_lolz(order_id, plan, amount, lang)
            if provider == "xrocket":
                return await self._checkout_xrocket(order_id, user_id, plan, amount, lang)
            if provider == "stars":
                return await self._checkout_stars(order_id, plan, amount, lang)
            raise CheckoutError(f"Unknown provider {provider}")
        except (CheckoutError, TributeError, ProviderError, ValueError) as exc:
            await repo.set_order_status(self.db, order_id, "failed")
            raise CheckoutError(str(exc)) from exc

    def _invoice_desc(self, plan: Any, lang: str) -> str:
        if str(plan["code"]).startswith("key_"):
            return t(lang, "invoice_desc_key", title=plan_title(plan, lang))
        return t(lang, "invoice_desc", days=int(plan["days"]))

    async def _checkout_tribute(
        self, order_id: int, user_id: int, plan: Any, amount: int, lang: str
    ) -> Checkout:
        if self.tribute is None:
            raise CheckoutError(t(lang, "checkout_err_not_configured", provider="Tribute"))
        currency = str(plan["currency"])
        response = await self.tribute.create_order(
            amount=amount,
            currency=currency,
            title=plan_title(plan, lang),
            description=self._invoice_desc(plan, lang),
            period=str(plan["period"]),
            customer_id=customer_id_for(user_id),
            stars_amount=int(plan["stars_amount"]) or None,
        )
        order_uuid = str(response.get("uuid") or "")
        if not order_uuid:
            raise CheckoutError(
                t(lang, "checkout_err_no_order_id", provider="Tribute")
            )
        payment_url = response.get("paymentUrl") or None
        webapp_url = response.get("webappPaymentUrl") or None
        url = payment_url or webapp_url
        if not url:
            raise CheckoutError(
                t(lang, "checkout_err_no_payment_link", provider="Tribute")
            )

        await repo.set_order_tribute(
            self.db,
            order_id=order_id,
            uuid=order_uuid,
            payment_url=payment_url,
            webapp_url=webapp_url,
        )
        await repo.set_order_external(
            self.db,
            order_id=order_id,
            provider="tribute",
            external_id=order_uuid,
            payment_url=payment_url,
            webapp_url=webapp_url,
            charge_amount=f"{Decimal(amount) / 100:.2f}",
            charge_currency=currency.upper(),
        )
        return Checkout(
            order_id,
            "tribute",
            order_uuid,
            url,
            f"{Decimal(amount) / 100:.2f}",
            currency.upper(),
        )

    async def _checkout_tribute_link(
        self, order_id: int, user_id: int, plan: Any, amount: int, lang: str
    ) -> Checkout:
        url = str(getattr(self.config, "tribute_subscription_url", "") or "")
        if not url:
            raise CheckoutError(t(lang, "checkout_err_tribute_link_missing"))
        _, discount, promo_code = await self.effective_price(
            user_id, plan, provider="tribute_link"
        )
        if promo_code and discount:
            separator = "&" if "?" in url else "?"
            url = f"{url}{separator}promoCode={promo_code}"
        currency = str(plan["currency"]).upper()
        external_id = f"tribute_link:{order_id}"
        await repo.set_order_external(
            self.db,
            order_id=order_id,
            provider="tribute_link",
            external_id=external_id,
            payment_url=url,
            charge_amount=f"{Decimal(amount) / 100:.2f}",
            charge_currency=currency,
        )
        return Checkout(
            order_id,
            "tribute_link",
            external_id,
            url,
            f"{Decimal(amount) / 100:.2f}",
            currency,
        )

    async def _checkout_cryptobot(
        self, order_id: int, plan: Any, price_minor: int, lang: str
    ) -> Checkout:
        if self.cryptobot is None:
            raise CheckoutError(t(lang, "checkout_err_not_configured", provider="CryptoBot"))
        charge, asset = self._cryptobot_charge(plan, price_minor, lang)
        external_id, pay_url = await self.cryptobot.create_invoice(
            order_id=order_id,
            amount=charge,
            description=self._invoice_desc(plan, lang),
        )
        await repo.set_order_external(
            self.db,
            order_id=order_id,
            provider="cryptobot",
            external_id=external_id,
            payment_url=pay_url,
            charge_amount=f"{charge:.2f}",
            charge_currency=asset,
        )
        return Checkout(
            order_id, "cryptobot", external_id, pay_url, f"{charge:.2f}", asset
        )

    async def _checkout_lolz(
        self, order_id: int, plan: Any, price_minor: int, lang: str
    ) -> Checkout:
        if self.lolz is None:
            raise CheckoutError(t(lang, "checkout_err_not_configured", provider="Lolz"))
        charge, currency = self._lolz_charge(plan, price_minor, lang)
        external_id, pay_url = await self.lolz.create_invoice(
            order_id=order_id,
            amount=charge,
            currency=currency,
            description=self._invoice_desc(plan, lang),
            success_url=f"{self.config.public_base_url}/payment/success",
            callback_url=self.config.lolz_webhook_url,
        )
        await repo.set_order_external(
            self.db,
            order_id=order_id,
            provider="lolz",
            external_id=external_id,
            payment_url=pay_url,
            charge_amount=f"{charge:.2f}",
            charge_currency=currency,
        )
        return Checkout(
            order_id, "lolz", external_id, pay_url, f"{charge:.2f}", currency
        )

    async def _checkout_xrocket(
        self, order_id: int, user_id: int, plan: Any, price_minor: int, lang: str
    ) -> Checkout:
        if self.xrocket is None:
            raise CheckoutError(t(lang, "checkout_err_not_configured", provider="xRocket"))
        usd, asset = self._xrocket_charge(plan, price_minor, lang)
        user_row = await repo.get_user(self.db, user_id)
        username = None
        if user_row is not None and user_row["username"]:
            username = str(user_row["username"])
        bot_username = str(getattr(self.config, "bot_username", "") or "").lstrip("@")
        if bot_username:
            return_url = f"https://t.me/{bot_username}"
            success_url = f"{return_url}?start=paid_{order_id}"
            cancel_url = return_url
        else:
            success_url = f"{self.config.public_base_url}/payment/success"
            cancel_url = f"{self.config.public_base_url}/payment/fail"
        try:
            external_id, pay_url = await self.xrocket.create_invoice(
                order_id=order_id,
                amount_usd=usd,
                description=self._invoice_desc(plan, lang),
                success_url=success_url,
                cancel_url=cancel_url,
                callback_url=self.config.xrocket_webhook_url,
                user_id=user_id,
                username=username,
            )
        except ProviderError as exc:
            raise CheckoutError(str(exc)) from exc
        await repo.set_order_external(
            self.db,
            order_id=order_id,
            provider="xrocket",
            external_id=external_id,
            payment_url=pay_url,
            charge_amount=f"{usd:.2f}",
            charge_currency=asset,
        )
        return Checkout(order_id, "xrocket", external_id, pay_url, f"{usd:.2f}", asset)

    async def _checkout_stars(
        self, order_id: int, plan: Any, price_minor: int, lang: str
    ) -> Checkout:
        stars, _ = self._stars_charge(plan, price_minor, lang)
        title = plan_title(plan, lang)[:32]
        try:
            pay_url = await self.bot.create_invoice_link(
                title=title,
                description=self._invoice_desc(plan, lang)[:255],
                payload=f"stars:{order_id}"[:128],
                provider_token="",
                currency="XTR",
                prices=[LabeledPrice(label=title, amount=stars)],
            )
        except TelegramBadRequest as exc:
            raise CheckoutError(
                t(lang, "checkout_err_stars_invoice", error=exc)
            ) from exc
        if not pay_url:
            raise CheckoutError(
                t(lang, "checkout_err_no_payment_link", provider="Stars")
            )
        external_id = f"stars:{order_id}"
        await repo.set_order_external(
            self.db,
            order_id=order_id,
            provider="stars",
            external_id=external_id,
            payment_url=pay_url,
            charge_amount=str(stars),
            charge_currency="XTR",
        )
        return Checkout(
            order_id, "stars", external_id, pay_url, str(stars), "XTR"
        )

    # ── Tribute webhooks ──────────────────────────────────────────────────

    async def handle_tribute_event(self, envelope: dict[str, Any]) -> None:
        name = str(envelope.get("name") or "")
        payload = envelope.get("payload")
        if not isinstance(payload, dict):
            raise ValueError("webhook payload must be an object")

        event_id = f"{name}:{payload.get('uuid')}:{envelope.get('created_at')}"
        await self._dispatch_tribute(name, payload)
        await repo.claim_event(
            self.db, provider="tribute", event_id=event_id, event_type=name or "unknown"
        )

    async def _dispatch_tribute(self, name: str, payload: dict[str, Any]) -> None:
        log.info("tribute event %s uuid=%s", name, payload.get("uuid"))
        match name:
            case "shop_order":
                if payload.get("status") == "paid":
                    await self._activate_tribute(payload)
            case "shop_order_charge_success":
                await self._activate_tribute(payload)
            case "shop_order_cancelled":
                await self._cancelled(payload)
            case "shop_order_charge_failed":
                await self._charge_failed(payload)
            case "shop_order_payment_failed":
                await self._payment_failed(payload)
            case "shop_order_refunded":
                await self._refunded(payload)
            case _:
                log.debug("ignored tribute event %s", name)

    async def _find_tribute_order(self, payload: dict[str, Any]):
        order_uuid = str(payload.get("uuid") or "")
        if order_uuid:
            order = await repo.get_order_by_uuid(self.db, order_uuid)
            if order is not None:
                return order

        user_id = parse_customer_id(payload.get("customerId"))
        if user_id is not None:
            order = await repo.get_latest_pending_order(self.db, user_id)
            if order is not None:
                if order_uuid and not order["uuid"]:
                    await repo.set_order_uuid(
                        self.db, order_id=int(order["id"]), uuid=order_uuid
                    )
                return order

        await notify_admins(
            self.bot,
            self.config.admin_ids,
            "⚠️ Вебхук Tribute: не найден заказ "
            f"uuid={order_uuid or '—'} customerId={payload.get('customerId') or '—'}. "
            "Доступ не выдан.",
        )
        return None

    async def _activate_tribute(self, payload: dict[str, Any]) -> None:
        order = await self._find_tribute_order(payload)
        if order is None:
            return

        customer_id = parse_customer_id(payload.get("customerId"))
        if customer_id is not None and customer_id != int(order["user_id"]):
            log.warning(
                "customerId mismatch for order %s: local=%s webhook=%s",
                order["uuid"],
                order["user_id"],
                customer_id,
            )

        member_end = parse_iso_ts(payload.get("memberExpiresAt"))
        payment_key = f"{order['uuid'] or order['id']}:{member_end or 'initial'}"
        await self._grant_order(
            order,
            source="tribute",
            payment_key=payment_key,
            amount=f"{Decimal(int(order['amount'])) / 100:.2f}",
            currency=str(order["currency"]).upper(),
            absolute_end=member_end,
        )

    async def _cancelled(self, payload: dict[str, Any]) -> None:
        order = await self._find_tribute_order(payload)
        if order is None:
            return

        await repo.set_order_auto_renew(self.db, int(order["id"]), False)
        if order["status"] != "paid":
            await repo.set_order_status(self.db, int(order["id"]), "cancelled")

        ends_at = await repo.access_until(self.db, int(order["user_id"]))
        reason = payload.get("cancelReason") or "—"
        await self._safe_send(
            int(order["user_id"]),
            t(
                await self._lang(int(order["user_id"])),
                "payment_auto_off",
                reason=reason,
                until=format_until(ends_at),
            ),
        )

    async def _charge_failed(self, payload: dict[str, Any]) -> None:
        order = await self._find_tribute_order(payload)
        if order is None:
            return

        retries = int(payload.get("chargeRetries") or 1)
        ends_at = await repo.access_until(self.db, int(order["user_id"]))
        await self._safe_send(
            int(order["user_id"]),
            t(
                await self._lang(int(order["user_id"])),
                "payment_charge_failed",
                retries=retries,
                until=format_until(ends_at),
            ),
        )
        if retries >= 3:
            await notify_admins(
                self.bot,
                self.config.admin_ids,
                f"⚠️ Tribute: 3 неудачных списания по заказу {order['uuid']} "
                f"(user {order['user_id']}).",
            )

    async def _payment_failed(self, payload: dict[str, Any]) -> None:
        order = await self._find_tribute_order(payload)
        if order is None:
            return
        user_id = int(order["user_id"])
        lang = await self._lang(user_id)
        error = (
            payload.get("errorMessage")
            or payload.get("errorCode")
            or t(lang, "payment_error_unknown")
        )
        await self._safe_send(
            user_id,
            t(lang, "payment_failed", error=error),
        )

    async def _refunded(self, payload: dict[str, Any]) -> None:
        order = await self._find_tribute_order(payload)
        if order is None:
            return

        user_id = int(order["user_id"])
        lang = await self._lang(user_id)
        status = str(payload.get("status") or "")
        if status != "completed":
            await self._safe_send(
                user_id,
                t(lang, "payment_refund_init"),
            )
            return

        refund_id = str(
            payload.get("transactionId")
            or payload.get("refundedAt")
            or f"order:{order['uuid'] or order['id']}"
        )
        raw_amount = payload.get("amount")
        refund_amount = (
            f"{Decimal(int(raw_amount)) / 100:.2f}"
            if isinstance(raw_amount, int)
            else f"{Decimal(int(order['amount'])) / 100:.2f}"
        )
        refund_currency = str(payload.get("currency") or order["currency"]).upper()

        # Claim the refund first. If a retry/concurrent webhook already claimed
        # it, do not revoke another paid period.
        refund_row, inserted = await repo.record_refund(
            self.db,
            provider="tribute",
            refund_id=refund_id,
            order_id=int(order["id"]),
            payment_id=None,
            entitlement_id=None,
            user_id=user_id,
            amount=refund_amount,
            currency=refund_currency,
            days_revoked=0,
        )
        if not inserted:
            log.info("duplicate refund %s for order %s, skipping", refund_id, order["id"])
            return

        ent_id, payment_id, days_revoked, remaining = await repo.revoke_single_paid_period(
            self.db, order_id=int(order["id"])
        )
        await repo.update_refund_details(
            self.db,
            refund_row_id=int(refund_row["id"]),
            payment_id=payment_id,
            entitlement_id=ent_id,
            days_revoked=days_revoked,
        )
        await repo.set_order_auto_renew(self.db, int(order["id"]), False)
        if remaining == 0:
            await repo.set_order_status(self.db, int(order["id"]), "refunded")

        remaining_until = await repo.access_until(self.db, user_id)
        if remaining_until > now_ts():
            await self._safe_send(
                user_id,
                t(
                    lang,
                    "payment_refund_partial",
                    days=days_revoked,
                    until=format_until(remaining_until),
                ),
            )
            return

        await self._safe_send(user_id, t(lang, "payment_refund_closed"))
        member = await repo.get_member(self.db, user_id)
        origin = member["origin"] if member is not None else "unknown"
        if origin == "bot":
            await self.access.kick(user_id, reason="refund")

    # ── user cancel / resume ──────────────────────────────────────────────

    async def cancel_subscription(self, user_id: int) -> tuple[bool, str, int]:
        """Turn off auto-renewal while keeping the already paid period intact."""
        until = await repo.access_until(self.db, user_id)
        order = await repo.get_latest_tribute_subscription(self.db, user_id)
        if order is None:
            order = await repo.get_latest_paid_order(self.db, user_id)
        if until <= now_ts() and order is None:
            return False, "no_subscription", 0
        if order is None:
            return False, "no_subscription", until
        if order["provider"] != "tribute" or order["period"] == "onetime":
            return False, "no_auto_renew", until
        if not order["auto_renew"]:
            return False, "already_canceled", until
        if self.tribute is None:
            return False, "tribute_unavailable", until
        try:
            await self.tribute.cancel_order(str(order["uuid"]))
        except TributeError as exc:
            log.warning(
                "tribute cancel_order(%s) returned error: %s", order["uuid"], exc
            )
            return False, "tribute_error", until
        await repo.set_order_auto_renew(self.db, int(order["id"]), False)
        return True, "canceled", until

    async def resume_subscription(self, user_id: int) -> tuple[bool, str, int]:
        """Tribute has no upstream resume endpoint; a new purchase is required."""
        until = await repo.access_until(self.db, user_id)
        order = await repo.get_latest_tribute_subscription(self.db, user_id)
        if order is None or until <= now_ts():
            return False, "no_subscription", until
        if order["auto_renew"]:
            return False, "already_active", until
        return False, "tribute_resume_unsupported", until

    # ── CryptoBot / Lolz webhooks ─────────────────────────────────────────

    async def handle_cryptobot_event(self, body: Any) -> None:
        event = CryptoBotProvider.parse_event(body)
        if event is None:
            raise ValueError("invalid CryptoBot payload")
        if not event.paid:
            log.info("cryptobot invoice %s is not paid yet", event.invoice_id)
            return

        order = await repo.get_order_by_external(
            self.db, provider="cryptobot", external_id=event.invoice_id
        )
        if order is None:
            await notify_admins(
                self.bot,
                self.config.admin_ids,
                f"⚠️ CryptoBot: неизвестный счёт {event.invoice_id}. Доступ не выдан.",
            )
            raise WebhookRejected("unknown invoice")

        self._verify_order(
            order,
            provider="cryptobot",
            order_id=event.order_id,
            amount=event.amount,
            currency=event.asset,
        )
        await self._grant_order(
            order,
            source="cryptobot",
            payment_key=f"invoice:{event.invoice_id}",
            amount=f"{event.amount:.2f}",
            currency=event.asset,
        )
        await repo.claim_event(
            self.db,
            provider="cryptobot",
            event_id=f"{event.invoice_id}:paid",
            event_type="invoice_paid",
        )

    async def handle_xrocket_event(self, body: Any) -> None:
        event = XRocketProvider.parse_event(body)
        if event is None:
            raise ValueError("invalid xRocket payload")
        if not event.invoice_id:
            # Unrelated event type/view: acknowledge to stop retries.
            return
        order = await repo.get_order_by_external(
            self.db, provider="xrocket", external_id=event.invoice_id
        )
        if order is None:
            # Acknowledge unknown invoices so xRocket does not pause webhook delivery.
            log.warning("xrocket webhook: unknown invoice %s", event.invoice_id)
            return
        if not event.paid:
            log.info(
                "xrocket invoice %s is not paid (terminal=%s)", event.invoice_id, event.terminal
            )
            return
        self._verify_order(
            order,
            provider="xrocket",
            order_id=event.order_id,
            amount=event.amount,
            currency=event.currency,
        )
        await self._grant_order(
            order,
            source="xrocket",
            payment_key=f"invoice:{event.invoice_id}",
            amount=f"{event.amount:.2f}",
            currency=event.currency or str(order["charge_currency"] or "USDT"),
        )
        await repo.claim_event(
            self.db,
            provider="xrocket",
            event_id=f"{event.invoice_id}:paid",
            event_type="invoice_paid",
        )

    async def handle_lolz_event(self, body: Any) -> None:
        event = LolzProvider.parse_event(body)
        if event is None:
            raise ValueError("invalid Lolz payload")
        if not event.paid:
            log.info("lolz invoice %s is not paid yet", event.invoice_id)
            return

        order = await repo.get_order_by_external(
            self.db, provider="lolz", external_id=event.invoice_id
        )
        if order is None:
            await notify_admins(
                self.bot,
                self.config.admin_ids,
                f"⚠️ Lolz: неизвестный счёт {event.invoice_id}. Доступ не выдан.",
            )
            raise WebhookRejected("unknown invoice")

        self._verify_order(
            order,
            provider="lolz",
            order_id=event.order_id,
            amount=event.amount,
            currency=event.currency or str(order["charge_currency"] or ""),
        )
        await self._grant_order(
            order,
            source="lolz",
            payment_key=f"invoice:{event.invoice_id}",
            amount=f"{event.amount:.2f}",
            currency=event.currency or str(order["charge_currency"] or ""),
        )
        await repo.claim_event(
            self.db,
            provider="lolz",
            event_id=f"{event.invoice_id}:paid",
            event_type="invoice_paid",
        )

    # ── Telegram Stars ────────────────────────────────────────────────────

    async def handle_pre_checkout(self, query: Any) -> None:
        if not getattr(self.config, "stars_enabled", False):
            lang = user_lang(getattr(query, "from_user", None))
            try:
                await self.bot.answer_pre_checkout_query(
                    query.id,
                    ok=False,
                    error_message=t(lang, "precheckout_stars_disabled"),
                )
            except TelegramBadRequest:
                log.exception("cannot answer pre_checkout_query")
            return
        payload = str(getattr(query, "invoice_payload", "") or "")
        order_id = self._stars_order_id(payload)
        order = (
            await repo.get_order_by_id(self.db, order_id) if order_id is not None else None
        )
        expected = None
        if order is not None:
            try:
                expected = int(order["charge_amount"] or 0)
            except (TypeError, ValueError):
                expected = None
        currency = str(getattr(query, "currency", "") or "").upper()
        amount = int(getattr(query, "total_amount", 0) or 0)
        ok = bool(
            order is not None
            and order["provider"] == "stars"
            and order["status"] == "pending"
            and currency == "XTR"
            and expected is not None
            and amount == expected
        )
        error = ""
        if not ok:
            lang = (
                await self._lang(int(order["user_id"]))
                if order is not None
                else user_lang(query.from_user)
            )
            error = t(lang, "precheckout_outdated")
        try:
            await self.bot.answer_pre_checkout_query(
                query.id, ok=ok, error_message=error or None
            )
        except TelegramBadRequest:
            log.exception("cannot answer pre_checkout_query")

    async def handle_successful_payment(self, message: Any) -> None:
        payment = message.successful_payment
        payload = str(getattr(payment, "invoice_payload", "") or "")
        order_id = self._stars_order_id(payload)
        order = (
            await repo.get_order_by_id(self.db, order_id) if order_id is not None else None
        )
        if order is None or order["provider"] != "stars":
            await notify_admins(
                self.bot,
                self.config.admin_ids,
                f"⚠️ Stars: платёж по неизвестному заказу payload={payload!r}.",
            )
            return
        try:
            expected = int(order["charge_amount"] or 0)
        except (TypeError, ValueError):
            expected = 0
        amount = int(getattr(payment, "total_amount", 0) or 0)
        currency = str(getattr(payment, "currency", "") or "").upper()
        if amount != expected or currency != "XTR":
            await notify_admins(
                self.bot,
                self.config.admin_ids,
                f"⚠️ Stars: сумма/валюта не совпали по заказу {order_id}: "
                f"{amount} {currency}, ожидалось {expected} XTR.",
            )
            return
        charge_id = str(getattr(payment, "telegram_payment_charge_id", "") or order_id)
        await self._grant_order(
            order,
            source="stars",
            payment_key=f"stars:{charge_id}",
            amount=str(amount),
            currency="XTR",
        )

    @staticmethod
    def _stars_order_id(payload: str) -> int | None:
        if not payload.startswith("stars:"):
            return None
        try:
            return int(payload.split(":", 1)[1])
        except (TypeError, ValueError):
            return None

    def _verify_order(
        self,
        order: Any,
        *,
        provider: str,
        order_id: str,
        amount: Decimal,
        currency: str,
    ) -> None:
        if str(order["id"]) != order_id:
            raise WebhookRejected("order id mismatch")
        if str(order["provider"]) != provider:
            raise WebhookRejected("provider mismatch")

        expected_currency = str(order["charge_currency"] or "").upper()
        if currency and expected_currency and currency.upper() != expected_currency:
            raise WebhookRejected("currency mismatch")

        raw_amount = order["charge_amount"]
        try:
            expected_amount = Decimal(str(raw_amount))
        except (InvalidOperation, TypeError, ValueError):
            raise WebhookRejected("order has no expected amount") from None
        if abs(amount - expected_amount) > Decimal("0.011"):
            raise WebhookRejected("amount mismatch")

    # ── shared activation ─────────────────────────────────────────────────

    async def _grant_order(
        self,
        order: Any,
        *,
        source: str,
        payment_key: str,
        amount: str,
        currency: str,
        absolute_end: int | None = None,
    ) -> None:
        user_id = int(order["user_id"])
        plan = await repo.get_plan(self.db, int(order["plan_id"]))
        if plan is None:
            await notify_admins(
                self.bot,
                self.config.admin_ids,
                f"⚠️ Заказ {order['id']} ссылается на удалённый тариф {order['plan_id']}.",
            )
            return

        await repo.set_member_origin(self.db, user_id=user_id, origin="bot")
        payment, _ = await repo.record_payment(
            self.db,
            provider=source,
            provider_payment_id=payment_key,
            order_id=int(order["id"]),
            user_id=user_id,
            amount=amount,
            currency=currency,
        )
        payment_id = int(payment["id"])

        # A repeated webhook (or a retry after a crash) must never extend access twice.
        existing = await repo.entitlement_by_payment(self.db, payment_id)
        if existing is not None:
            await repo.mark_payment_applied(self.db, payment_id, "duplicate")
            # Heal a crash between the entitlement insert and referral/promo bookkeeping.
            await self._after_payment(order, plan, user_id)
            log.info("payment %s already applied, skipping", payment_key)
            return

        if str(plan["code"]).startswith("key_"):
            await repo.mark_payment_applied(self.db, payment_id, "applied")
            await repo.set_order_status(self.db, int(order["id"]), "paid")
            await self.deliver_key(
                user_id=user_id,
                plan=plan,
                source=source,
                amount=amount,
                currency=currency,
            )
            return

        now = now_ts()
        current_end = await repo.access_until(self.db, user_id)
        period_start = max(now, current_end)
        ends_at = next_entitlement_end(
            now=now,
            current_end=current_end,
            days=None if absolute_end is not None else int(plan["days"]),
            absolute_end=absolute_end,
        )
        await repo.create_entitlement_for_payment(
            self.db,
            user_id=user_id,
            order_id=int(order["id"]),
            payment_id=payment_id,
            source=source,
            starts_at=period_start,
            ends_at=ends_at,
        )
        await repo.mark_payment_applied(self.db, payment_id, "applied")
        await repo.clear_access_revoked(self.db, user_id=user_id)

        was_paid = order["status"] == "paid"
        await repo.set_order_status(self.db, int(order["id"]), "paid")
        await self._notify_purchase(
            order,
            plan,
            source=source,
            amount=amount,
            currency=currency,
            ends_at=ends_at,
            renewal=was_paid,
        )
        await self._after_payment(order, plan, user_id)

        if was_paid and ends_at <= current_end:
            log.info("duplicate payment for order %s, message skipped", order["id"])
            return

        user_row = await repo.get_user(self.db, user_id)
        lang = user_lang(user_row) if user_row else "ru"
        title = (
            t(lang, "payment_title_renew")
            if was_paid
            else t(lang, "payment_title_first")
        )
        provider_title = self.provider_title(source, lang)
        text = t(
            lang,
            "payment_success",
            title=title,
            provider=provider_title,
            until=format_until(ends_at),
            plan=plan_title(plan, lang),
            amount=format_money(int(order["amount"]), str(order["currency"])),
        )

        if not await self.access.is_in_chat(user_id):
            await self.access.send_invite(user_id, force=True, reason="payment")
        await self._safe_send(user_id, text)

        log.info(
            "access activated user=%s order=%s provider=%s until=%s",
            user_id,
            order["id"],
            source,
            ends_at,
        )

    async def key_plan(self, offer: Any) -> Any | None:
        """Hidden shadow plan backing a key offer checkout.

        Re-synced from the offer on every call so admin edits (title, price)
        are reflected immediately.
        """
        code = f"key_{int(offer['id'])}"
        try:
            price = parse_price_to_minor(str(offer["price"]))
        except ValueError:
            log.warning("key offer %s has an invalid price", offer["id"])
            return None
        await repo.add_plan(
            self.db,
            code=code,
            title=str(offer["title"]),
            title_en=str(offer["title_en"] or ""),
            days=1,
            period="onetime",
            price=price,
            currency=str(offer["currency"]).lower(),
        )
        await repo.deactivate_plan(self.db, code)  # keep it out of the plan lists
        return await repo.get_plan_by_code(self.db, code)

    async def deliver_key(
        self,
        *,
        user_id: int,
        plan: Any,
        source: str,
        amount: str,
        currency: str,
    ) -> None:
        try:
            offer_id = int(str(plan["code"]).split("_", 1)[1])
        except (IndexError, ValueError):
            offer_id = 0
        offer = await repo.get_key_offer(self.db, offer_id)
        lang = await self._lang(user_id)
        sold = offer is not None and await repo.mark_key_offer_sold(
            self.db, offer_id
        )
        if offer is None or not str(offer["secret"] or "").strip() or not sold:
            await notify_admins(
                self.bot,
                self.config.admin_ids,
                "⚠️ <b>Оплата за ключ без товара</b>\n\n"
                f"👤 <code>{user_id}</code> · 💳 {source} · {amount} {currency}\n"
                f"Оффер #{offer_id}: нет секрета или уже продан. "
                "Выдай вручную или сделай возврат.",
            )
            await self._safe_send(user_id, t(lang, "key_sold_out"))
            return
        await self._safe_send(
            user_id,
            t(
                lang,
                "key_delivered",
                title=html.escape(str(offer["title"])),
                content=html.escape(str(offer["secret"])),
            ),
        )
        await notify_admins(
            self.bot,
            self.config.admin_ids,
            "🔑 <b>Продан ключ</b>\n\n"
            f"📦 {html.escape(str(offer['title']))}\n"
            f"👤 <code>{user_id}</code>\n"
            f"💳 {self.provider_title(source)} · {amount} {currency}",
        )

    async def _notify_purchase(
        self,
        order: Any,
        plan: Any,
        *,
        source: str,
        amount: str,
        currency: str,
        ends_at: int,
        renewal: bool,
    ) -> None:
        user_id = int(order["user_id"])
        user_row = await repo.get_user(self.db, user_id)
        name = (
            html.escape(str(user_row["first_name"]))
            if user_row is not None and user_row["first_name"]
            else "—"
        )
        username = (
            "@" + html.escape(str(user_row["username"]))
            if user_row is not None and user_row["username"]
            else "без username"
        )
        title = "🔄 <b>Продление приватки</b>" if renewal else "💰 <b>Новая покупка приватки</b>"
        await notify_admins(
            self.bot,
            self.config.admin_ids,
            f"{title}\n\n"
            f"👤 {name} · {username}\n"
            f"🆔 <code>{user_id}</code>\n"
            f"📦 {html.escape(plan_title(plan, 'ru'))} · {int(plan['days'])} дн.\n"
            f"💳 {self.provider_title(source)} · {amount} {currency}\n"
            f"📅 Доступ до {format_until(ends_at)}\n"
            f"🧾 Заказ #{int(order['id'])}",
        )

    async def _after_payment(self, order: Any, plan: Any, user_id: int) -> None:
        """Consume a discount promo and reward the referrer on the first payment."""
        if order["promo_code"]:
            promo = await repo.consume_order_promo(
                self.db, user_id=user_id, code=str(order["promo_code"])
            )
            if promo is not None:
                log.info("promo %s consumed by %s", promo["code"], user_id)

        reward = await repo.reward_referral(self.db, referred_id=user_id)
        if reward is None:
            return
        referrer_id, _ = reward
        bonus_days = max(1, round(int(plan["days"]) * 0.1))
        await repo.upsert_user(self.db, referrer_id, None, None)
        await repo.create_manual_entitlement(
            self.db, user_id=referrer_id, days=bonus_days, admin_id=0
        )
        await repo.mark_referral_rewarded(
            self.db, referred_id=user_id, bonus_days=bonus_days
        )
        referrer_lang = await self._lang(referrer_id)
        await self._safe_send(
            referrer_id,
            t(referrer_lang, "referral_bonus", bonus_days=bonus_days),
        )
        log.info("referral reward %s -> %s (+%s days)", user_id, referrer_id, bonus_days)

        # Milestone: after N paid referrals the referrer gets a free week on top.
        milestone = max(
            1, int(getattr(self.config, "referral_milestone_count", 2) or 2)
        )
        stats = await repo.referral_stats(self.db, referrer_id)
        if stats["rewarded"] == milestone:
            await repo.create_manual_entitlement(
                self.db, user_id=referrer_id, days=7, admin_id=0
            )
            await self._safe_send(
                referrer_id,
                t(referrer_lang, "referral_milestone", count=milestone),
            )
            log.info(
                "referral milestone: %s reached %s paid referrals",
                referrer_id,
                milestone,
            )

    # ── pending order recovery ────────────────────────────────────────────

    async def reconcile_pending_orders(
        self, *, limit: int = 50, ttl_seconds: int = 48 * 3600
    ) -> None:
        """Catch payments whose webhook was lost: ask the provider for the status."""
        now = now_ts()
        rows = await repo.list_pending_orders(
            self.db, created_after=now - 7 * 86_400, limit=limit
        )
        paid_now = 0
        expired = 0
        for order in rows:
            try:
                if now - int(order["created_at"]) > ttl_seconds:
                    await repo.set_order_status(self.db, int(order["id"]), "failed")
                    expired += 1
                    continue

                provider = str(order["provider"])
                if provider == "tribute" and self.tribute is not None and order["uuid"]:
                    data = await self.tribute.get_order(str(order["uuid"]))
                    if data.get("status") == "paid":
                        paid_now += 1
                        member_end = parse_iso_ts(data.get("memberExpiresAt"))
                        payment_key = (
                            f"{order['uuid']}:{member_end or 'initial'}"
                        )
                        await self._grant_order(
                            order,
                            source="tribute",
                            payment_key=payment_key,
                            amount=f"{Decimal(int(order['amount'])) / 100:.2f}",
                            currency=str(order["currency"]).upper(),
                            absolute_end=member_end,
                        )
                    continue

                if (
                    provider == "cryptobot"
                    and self.cryptobot is not None
                    and order["external_id"]
                ):
                    invoice = await self.cryptobot.get_invoice(str(order["external_id"]))
                    if invoice is not None and invoice.get("status") == "paid":
                        paid_now += 1
                        await self.handle_cryptobot_event({"payload": invoice})
                    continue

                if (
                    provider == "xrocket"
                    and self.xrocket is not None
                    and order["external_id"]
                ):
                    invoice = await self.xrocket.get_invoice(str(order["external_id"]))
                    if invoice is not None and str(invoice.get("status") or "").lower() in {
                        "paid",
                        "completed",
                    }:
                        paid_now += 1
                        await self.handle_xrocket_event(
                            {
                                "type": "invoice",
                                "data": {
                                    "event": "invoice_status_changed",
                                    "invoice": invoice,
                                },
                            }
                        )
                    continue

                # Lolz does not expose an invoice lookup in the ported adapter.
            except Exception:  # noqa: BLE001 - one order must not stop the pass
                log.exception("pending order %s check failed", order["id"])
        if rows:
            log.info(
                "orders reconcile: pending=%d paid_now=%d expired=%d",
                len(rows),
                paid_now,
                expired,
            )

    async def _safe_send(self, user_id: int, text: str) -> bool:
        try:
            await ui.render_and_send(self.bot, user_id, text, db=self.db)
            return True
        except TelegramForbiddenError:
            log.warning("user %s blocked the bot", user_id)
            return False
        except TelegramBadRequest as exc:
            log.warning("cannot message %s: %s", user_id, exc)
            return False
